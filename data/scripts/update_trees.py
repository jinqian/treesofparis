#!/usr/bin/env python3
"""Download the open tree datasets (Paris Open Data "les-arbres", then the neighbouring towns: see gpso.py) and build
the app's pre-packaged `trees.db`. Every tree gets the town it stands in (`city`) and its dataset (`source`).

The database schema is taken from Room's exported schema JSON (android/core/data/schemas/), so the Room entities stay the
single source of truth. When the cleaned data changes, the data version (android/core/data/trees-db-version.txt) is bumped;
the app then replaces the old copy of the tree data on existing installs.

Standard library only. Usage (from the repository root):

    python3 data/scripts/update_trees.py                 # download, clean, build
    python3 data/scripts/update_trees.py --skip-download # rebuild from data/raw/les-arbres.csv and gpso-arbres.csv

It also links each species to its French Wikipedia article, found through Wikidata (taxon name, P225), with a
fallback to the genus article. Answers are cached in data/wikipedia-titles.json so monthly runs only look up new
names; --no-wikipedia-lookup builds from the cache alone.

Each run also writes android/core/data/trees-db-meta.json: when the data was extracted, from where, the dataset's own
« last modified » date, and how many records were kept or dropped. The app shows the extraction date from it.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

# The source modules sit next to this script; isolated mode (python3 -I) leaves its folder off the path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import communes as communes_module  # noqa: E402
import gpso  # noqa: E402
import hauts_de_seine  # noqa: E402
import remarkable  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
EXPORT_URL = (
    "https://opendata.paris.fr/api/explore/v2.1/catalog/datasets/les-arbres/exports/csv?delimiter=%3B"
)
METADATA_URL = "https://opendata.paris.fr/api/explore/v2.1/catalog/datasets/les-arbres"
DATASET_PAGE = "https://opendata.paris.fr/explore/dataset/les-arbres/information/"
WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
WIKIDATA_BATCH = 80
USER_AGENT = "treesofparis-data-update (+https://github.com/jinqian/treesofparis)"

# Must match GeoBounds.COVERAGE in :core:domain (checked by the tests): south, west, north, east.
COVERAGE = (48.735, 2.150, 48.950, 2.480)

EXPECTED_FIELDS = (
    "idbase",
    "arrondissement",
    "complementadresse",
    "adresse",
    "libellefrancais",
    "genre",
    "espece",
    "varieteoucultivar",
    "circonferenceencm",
    "hauteurenm",
    "stadedeveloppement",
    "remarquable",
    "geo_point_2d",
)

STAGES = {
    "Jeune (arbre)": "Jeune",
    "Jeune (arbre)Adulte": "Jeune adulte",
    "Adulte": "Adulte",
    "Mature": "Mature",
}

COLUMNS = (
    "id",
    "common_name",
    "genus",
    "species",
    "cultivar",
    "circumference_cm",
    "height_m",
    "stage",
    "remarkable",
    "address",
    "arrondissement",
    "lat",
    "lon",
    "city",
    "source",
    "height_class",
)

PARIS_SOURCE = "paris"
PARIS_CITY = "Paris"
# Paris's own areas in the dataset; its other trees stand in neighbouring towns (cemeteries, sports grounds).
PARIS_AREAS = ("PARIS ", "BOIS DE ")


TAXON_COLUMNS = ("genus", "species", "wikipedia_title", "genus_only")


class SchemaError(Exception):
    """The dataset or the Room schema does not look like what this script expects."""


@dataclass
class Report:
    total: int = 0
    kept: int = 0
    invalid_coordinates: int = 0
    outside_coverage: int = 0
    duplicates: int = 0

    def __str__(self) -> str:
        return (
            f"{self.total} records read, {self.kept} kept; dropped: {self.invalid_coordinates} invalid coordinates, "
            f"{self.outside_coverage} outside the coverage area, {self.duplicates} duplicate ids"
        )


# --- download / read -----------------------------------------------------------------------------------------------


def download(dest: Path, url: str = EXPORT_URL) -> Path:
    """Downloads a full CSV export to [dest] atomically and writes a SHA-256 checksum next to it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=300) as response, tempfile.NamedTemporaryFile(
        dir=dest.parent, delete=False
    ) as tmp:
        for chunk in iter(lambda: response.read(1 << 16), b""):
            digest.update(chunk)
            tmp.write(chunk)
    os.replace(tmp.name, dest)
    dest.with_suffix(dest.suffix + ".sha256").write_text(f"{digest.hexdigest()}  {dest.name}\n")
    return dest


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=";")
        missing = [name for name in EXPECTED_FIELDS if name not in (reader.fieldnames or [])]
        if missing:
            raise SchemaError(f"dataset is missing expected fields: {', '.join(missing)}")
        return list(reader)


# --- cleaning ------------------------------------------------------------------------------------------------------


def _text(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def _positive_int(value: str | None) -> int | None:
    """0 means "unknown" in this dataset."""
    try:
        number = int(float(value or ""))
    except ValueError:
        return None
    return number if number > 0 else None


def _coordinates(value: str | None) -> tuple[float, float] | None:
    try:
        lat, lon = (float(part) for part in (value or "").split(","))
    except ValueError:
        return None
    if lat == 0 and lon == 0:
        return None
    return lat, lon


def _in_coverage(lat: float, lon: float) -> bool:
    south, west, north, east = COVERAGE
    return south <= lat <= north and west <= lon <= east


def _cultivar(value: str | None) -> str | None:
    text = _text(value)
    return _text(text.strip("'\"")) if text else None


def _address(row: dict) -> str:
    parts = [p for p in (_text(row.get("adresse")), _text(row.get("complementadresse"))) if p]
    return ", ".join(parts)


def paris_city(arrondissement: str, lat: float, lon: float, communes=None) -> str:
    """« Paris » for an arrondissement or a Bois; otherwise the town holding the point (« Pantin »), found with
    [communes], or the département written in title case when it cannot tell."""
    if arrondissement.startswith(PARIS_AREAS):
        return PARIS_CITY
    found = communes.locate(lat, lon) if communes is not None else None
    return found or "-".join(part.capitalize() for part in arrondissement.lower().split("-"))


def clean(rows: list[dict], communes=None) -> tuple[list[dict], Report]:
    """Returns rows keyed by Room column name, sorted by id, and a report of what was dropped. [communes] names the
    town of the trees the City manages outside Paris (see [paris_city])."""
    report = Report(total=len(rows))
    seen: dict[int, dict] = {}
    for row in rows:
        coordinates = _coordinates(row.get("geo_point_2d"))
        try:
            tree_id = int(row["idbase"])
        except (TypeError, ValueError):
            coordinates = None
        if coordinates is None:
            report.invalid_coordinates += 1
            continue
        lat, lon = coordinates
        if not _in_coverage(lat, lon):
            report.outside_coverage += 1
            continue
        if tree_id in seen:
            report.duplicates += 1
            continue
        genus = _text(row.get("genre"))
        seen[tree_id] = {
            "id": tree_id,
            "common_name": _text(row.get("libellefrancais")) or genus or "Arbre",
            "genus": genus,
            "species": _text(row.get("espece")),
            "cultivar": _cultivar(row.get("varieteoucultivar")),
            "circumference_cm": _positive_int(row.get("circonferenceencm")),
            "height_m": _positive_int(row.get("hauteurenm")),
            "stage": STAGES.get(_text(row.get("stadedeveloppement")) or "", _text(row.get("stadedeveloppement"))),
            "remarkable": 1 if _text(row.get("remarquable")) == "OUI" else 0,
            "address": _address(row),
            "arrondissement": _text(row.get("arrondissement")) or "",
            "lat": lat,
            "lon": lon,
            "city": paris_city(_text(row.get("arrondissement")) or "", lat, lon, communes),
            "source": PARIS_SOURCE,
            "height_class": None,
        }
    cleaned = [seen[k] for k in sorted(seen)]
    report.kept = len(cleaned)
    return cleaned, report


def common_names(rows: list[dict]) -> dict:
    """(genus, species) and (genus, "") → the French name the Paris data uses most for them."""
    counts: dict[tuple, dict[str, int]] = {}
    for row in rows:
        if not row["genus"]:
            continue
        for key in ((row["genus"], row["species"] or ""), (row["genus"], "")):
            names = counts.setdefault(key, {})
            names[row["common_name"]] = names.get(row["common_name"], 0) + 1
    return {key: max(names, key=lambda n: (names[n], n)) for key, names in counts.items()}


def drop_near_duplicates(rows: list[dict], reference: list[dict], max_m: float = 1.0) -> tuple[list[dict], int]:
    """Drops the [rows] that stand within [max_m] metres of a [reference] tree of the same genus: the same tree,
    listed by two managers. Returns the rows kept and how many were dropped."""
    cell = 0.0001  # about 11 m of latitude: a tree's neighbours within 1 m are in its cell or the next ones
    grid: dict[tuple[int, int], list[dict]] = {}
    for tree in reference:
        grid.setdefault((int(tree["lat"] // cell), int(tree["lon"] // cell)), []).append(tree)
    kept, dropped = [], 0
    for tree in rows:
        y, x = int(tree["lat"] // cell), int(tree["lon"] // cell)
        near = (
            other
            for dy in (-1, 0, 1)
            for dx in (-1, 0, 1)
            for other in grid.get((y + dy, x + dx), ())
            if other["genus"] == tree["genus"]
            and distance_m(tree["lat"], tree["lon"], other["lat"], other["lon"]) <= max_m
        )
        if next(near, None) is None:
            kept.append(tree)
        else:
            dropped += 1
    return kept, dropped


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Equirectangular distance, exact enough within a few kilometres."""
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    y = math.radians(lat2 - lat1)
    return 6_371_000 * math.hypot(x, y)


def content_hash(rows: list[dict], links: list[dict] | None = None, remarkable_rows: list[dict] | None = None) -> str:
    """Hash of the shipped content: the trees, plus the Wikipedia links and remarkable trees' stories if any."""
    ordered = sorted(rows, key=lambda r: r["id"])
    content = ordered if links is None else {"trees": ordered, "taxon_links": links}
    if remarkable_rows:
        content = {"trees": ordered, "taxon_links": links or [], "remarkable_trees": remarkable_rows}
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def next_version(current: int, previous_hash: str | None, new_hash: str) -> int:
    """The data version goes up only when the cleaned content changed since the last build."""
    if previous_hash is None or previous_hash == new_hash:
        return current
    return current + 1


# --- Wikipedia links -----------------------------------------------------------------------------------------------

_GENUS = re.compile(r"^[A-Z][a-z]+$")
_INFRASPECIFIC = re.compile(r"\s+(?:f\.|var\.|subsp\.|ssp\.|cv\.)\s.*$")


def genus_name(genus: str | None) -> str | None:
    """The genus as a Wikidata taxon name, or None for placeholders such as « Non spécifié »."""
    return genus if genus and _GENUS.match(genus) else None


def species_name(genus: str | None, species: str | None) -> str | None:
    """« Platanus » + « x hispanica » → « Platanus × hispanica »; forms and subspecies are dropped; « sp. » → None."""
    if not genus_name(genus) or not species or species.strip() in ("sp.", "sp"):
        return None
    epithet = _INFRASPECIFIC.sub("", species.strip())
    epithet = re.sub(r"^x\s+", "× ", epithet)
    return f"{genus} {epithet}"


def parse_titles(response: dict) -> dict[str, str]:
    """Taxon name → French article title, from a SPARQL JSON response (first title alphabetically on duplicates)."""
    titles: dict[str, list[str]] = {}
    for binding in response.get("results", {}).get("bindings", []):
        url = binding["article"]["value"]
        title = urllib.parse.unquote(url.rsplit("/wiki/", 1)[1]).replace("_", " ")
        titles.setdefault(binding["name"]["value"], []).append(title)
    return {name: sorted(found)[0] for name, found in titles.items()}


def fetch_titles(names: list[str], genus: bool) -> dict[str, str]:
    """Asks Wikidata which French Wikipedia articles describe these taxon names."""
    values = " ".join(json.dumps(name, ensure_ascii=False) for name in names)
    # A genus name can also name an animal genus: keep plant genera only (rank genus, with an IPNI plant name ID).
    genus_filter = "?item wdt:P105 wd:Q34740 ; wdt:P961 ?ipni ." if genus else ""
    query = (
        f"SELECT ?name ?article WHERE {{ VALUES ?name {{ {values} }} ?item wdt:P225 ?name . {genus_filter} "
        "?article schema:about ?item ; schema:isPartOf <https://fr.wikipedia.org/> . }"
    )
    request = urllib.request.Request(
        f"{WIKIDATA_SPARQL}?format=json&query={urllib.parse.quote(query)}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/sparql-results+json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return parse_titles(json.load(response))


def resolve_titles(names, cache: dict, fetch, genus: bool) -> None:
    """Fills [cache] with a title (or None) for every name it does not know yet, asking [fetch] in batches."""
    missing = sorted({name for name in names if name not in cache})
    for start in range(0, len(missing), WIKIDATA_BATCH):
        batch = missing[start : start + WIKIDATA_BATCH]
        try:
            found = fetch(batch, genus)
        except (OSError, ValueError) as error:
            # Left out of the cache, so the next run asks again; the build goes on with what is known.
            print(f"WARNING: Wikidata lookup failed for {len(batch)} names ({error}); they will be retried next run.")
            continue
        for name in batch:
            cache[name] = found.get(name)


def taxon_links(rows: list[dict], cache: dict) -> list[dict]:
    """One link per distinct (genus, species) of the data: the species article, else the genus article, else none."""
    links = []
    pairs = sorted({(r["genus"], r["species"] or "") for r in rows if r["genus"]})
    for genus, species in pairs:
        species_title = cache["species"].get(species_name(genus, species) or "")
        genus_title = cache["genera"].get(genus_name(genus) or "")
        if species_title:
            links.append({"genus": genus, "species": species, "wikipedia_title": species_title, "genus_only": 0})
        elif genus_title:
            links.append({"genus": genus, "species": species, "wikipedia_title": genus_title, "genus_only": 1})
    return links


def load_wikipedia_cache(path: Path) -> dict:
    cache = json.loads(path.read_text()) if path.exists() else {}
    return {"species": cache.get("species", {}), "genera": cache.get("genera", {})}


def update_wikipedia_cache(rows: list[dict], cache: dict, fetch=fetch_titles) -> None:
    resolve_titles(
        (n for r in rows if (n := species_name(r["genus"], r["species"]))), cache["species"], fetch, genus=False
    )
    resolve_titles((n for r in rows if (n := genus_name(r["genus"]))), cache["genera"], fetch, genus=True)


def write_wikipedia_cache(path: Path, cache: dict) -> None:
    path.write_text(json.dumps(cache, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


# --- database ------------------------------------------------------------------------------------------------------


def latest_schema(schema_dir: Path, max_version: int) -> dict:
    """Room schema JSON with the highest version <= [max_version] (a data-only bump keeps the previous schema)."""
    versions = sorted(int(p.stem) for p in schema_dir.glob("*.json") if p.stem.isdigit() and int(p.stem) <= max_version)
    if not versions:
        raise SchemaError(f"no Room schema <= {max_version} in {schema_dir}; build :core:data first")
    return json.loads((schema_dir / f"{versions[-1]}.json").read_text())


def removed_tree_ids(previous_db: Path, rows: list[dict]) -> list[int]:
    """Ids of the trees in [previous_db] that [rows] no longer has: favorites of those trees will show as removed."""
    if not previous_db.exists():
        return []
    with contextlib.closing(sqlite3.connect(previous_db)) as db:
        previous = {row[0] for row in db.execute("SELECT id FROM trees")}
    return sorted(previous - {row["id"] for row in rows})


def build_db(
    rows: list[dict], schema: dict, out: Path, version: int, links: list[dict] = (), remarkable_rows: list[dict] = ()
) -> None:
    """Builds [out] atomically with exactly Room's schema, Room's identity hash and `user_version` = [version]."""
    database = schema["database"]
    entity = next((e for e in database.get("entities", []) if e["tableName"] == "trees"), None)
    if entity is None:
        raise SchemaError("Room schema has no `trees` table")
    schema_columns = {field["columnName"] for field in entity["fields"]}
    if schema_columns != set(COLUMNS):
        raise SchemaError(f"Room columns {sorted(schema_columns)} differ from the script's {sorted(COLUMNS)}")
    taxa = next((e for e in database.get("entities", []) if e["tableName"] == "taxon_links"), None)
    if links and taxa is None:
        raise SchemaError("Room schema has no `taxon_links` table; build :core:data first")
    if taxa is not None and {f["columnName"] for f in taxa["fields"]} != set(TAXON_COLUMNS):
        raise SchemaError(f"Room `taxon_links` columns differ from the script's {sorted(TAXON_COLUMNS)}")
    stories = next((e for e in database.get("entities", []) if e["tableName"] == "remarkable_trees"), None)
    if remarkable_rows and stories is None:
        raise SchemaError("Room schema has no `remarkable_trees` table; build :core:data first")
    if stories is not None and {f["columnName"] for f in stories["fields"]} != set(remarkable.COLUMNS):
        raise SchemaError(f"Room `remarkable_trees` columns differ from the script's {sorted(remarkable.COLUMNS)}")

    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out.parent, suffix=".db")
    os.close(fd)
    try:
        with contextlib.closing(sqlite3.connect(tmp_name)) as db, db:
            db.execute(entity["createSql"].replace("${TABLE_NAME}", "trees"))
            for index in entity.get("indices", []):
                db.execute(index["createSql"].replace("${TABLE_NAME}", "trees"))
            for query in database.get("setupQueries", []):
                db.execute(query)
            placeholders = ", ".join("?" for _ in COLUMNS)
            db.executemany(
                f"INSERT INTO trees ({', '.join(COLUMNS)}) VALUES ({placeholders})",
                ([row[c] for c in COLUMNS] for row in rows),
            )
            if taxa is not None:
                db.execute(taxa["createSql"].replace("${TABLE_NAME}", "taxon_links"))
                db.executemany(
                    f"INSERT INTO taxon_links ({', '.join(TAXON_COLUMNS)}) VALUES (?, ?, ?, ?)",
                    ([link[c] for c in TAXON_COLUMNS] for link in links),
                )
            if stories is not None:
                db.execute(stories["createSql"].replace("${TABLE_NAME}", "remarkable_trees"))
                db.executemany(
                    f"INSERT INTO remarkable_trees ({', '.join(remarkable.COLUMNS)}) "
                    f"VALUES ({', '.join('?' for _ in remarkable.COLUMNS)})",
                    ([row[c] for c in remarkable.COLUMNS] for row in remarkable_rows),
                )
            db.execute(f"PRAGMA user_version = {int(version)}")
        with contextlib.closing(sqlite3.connect(tmp_name, isolation_level=None)) as db:
            db.execute("VACUUM")
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, out)
    finally:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)


# --- CLI -----------------------------------------------------------------------------------------------------------


# --- extraction metadata -------------------------------------------------------------------------------------------


def extracted_at(raw: Path) -> str:
    """When the CSV was downloaded (its modification time), as an ISO 8601 UTC timestamp."""
    when = datetime.fromtimestamp(raw.stat().st_mtime, tz=timezone.utc)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_metadata(url: str = METADATA_URL) -> dict | None:
    """A dataset's Opendatasoft metadata, or None when it cannot be fetched (the build does not depend on it)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read()
        # Opendatasoft may answer in gzip even though urllib does not ask for it, and not always with a header.
        if body[:2] == b"\x1f\x8b":
            body = gzip.decompress(body)
        return json.loads(body)
    except (OSError, ValueError) as error:
        print(f"WARNING: could not read the dataset metadata ({error}); datasetModifiedAt left empty.")
        return None


def dataset_modified_at(metadata: dict | None) -> str | None:
    """The dataset's own « last modified » date from its Opendatasoft metadata."""
    return ((metadata or {}).get("metas") or {}).get("default", {}).get("modified")


def previous_dataset_modified_at(meta_file: Path) -> str | None:
    """Keeps the dataset date of the last download when the data is rebuilt without downloading."""
    if not meta_file.exists():
        return None
    return json.loads(meta_file.read_text()).get("datasetModifiedAt")


def build_meta(
    report: Report, version: int, extracted: str, dataset_modified: str | None, wikipedia_links: int = 0
) -> dict:
    return {
        "dataVersion": version,
        "datasetModifiedAt": dataset_modified,
        "dropped": {
            "duplicateIds": report.duplicates,
            "invalidCoordinates": report.invalid_coordinates,
            "outsideCoverage": report.outside_coverage,
        },
        "extractedAt": extracted,
        "license": "ODbL",
        "recordsKept": report.kept,
        "recordsRead": report.total,
        "source": DATASET_PAGE,
        "sourceExport": EXPORT_URL,
        "wikipediaLinks": wikipedia_links,
    }


def write_meta(path: Path, meta: dict) -> None:
    path.write_text(json.dumps(meta, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--raw", type=Path, default=REPO / "data/raw/les-arbres.csv", help="downloaded CSV")
    parser.add_argument("--gpso-raw", type=Path, default=REPO / "data/raw/gpso-arbres.csv", help="GPSO CSV")
    parser.add_argument(
        "--remarkable-raw",
        type=Path,
        default=REPO / "data/raw/arbres-remarquables.json",
        help="« Les arbres remarquables » JSON",
    )
    parser.add_argument(
        "--hds-raw",
        type=Path,
        default=REPO / "data/raw/hauts-de-seine-remarquables.json",
        help="Hauts-de-Seine « Arbres remarquables » JSON",
    )
    parser.add_argument("--communes", type=Path, default=REPO / "data/communes.geojson", help="town boundaries")
    parser.add_argument(
        "--refresh-communes", action="store_true", help="download the town boundaries again (geo.api.gouv.fr)"
    )
    parser.add_argument("--skip-download", action="store_true", help="reuse the CSV already in --raw")
    parser.add_argument("--output", type=Path, default=REPO / "android/core/data/src/main/assets/trees.db")
    parser.add_argument(
        "--schema-dir", type=Path, default=REPO / "android/core/data/schemas/fr.arbresdeparis.core.data.db.TreeDatabase"
    )
    parser.add_argument("--version-file", type=Path, default=REPO / "android/core/data/trees-db-version.txt")
    parser.add_argument("--hash-file", type=Path, default=REPO / "android/core/data/trees-db-content.sha256")
    parser.add_argument("--meta-file", type=Path, default=REPO / "android/core/data/trees-db-meta.json")
    parser.add_argument("--wikipedia-cache", type=Path, default=REPO / "data/wikipedia-titles.json")
    parser.add_argument(
        "--no-wikipedia-lookup", action="store_true", help="only use the cached Wikipedia titles, ask Wikidata nothing"
    )
    args = parser.parse_args(argv)

    if args.refresh_communes or not args.communes.exists():
        print(f"Downloading the town boundaries -> {args.communes.name}")
        print(f"{communes_module.fetch(args.communes, USER_AGENT)} towns")
    towns = communes_module.Communes.load(args.communes)
    if not args.skip_download:
        print(f"Downloading {EXPORT_URL}")
        download(args.raw)
        print(f"Downloading {gpso.EXPORT_URL}")
        download(args.gpso_raw, gpso.EXPORT_URL)
        print(f"Downloading {remarkable.EXPORT_URL}")
        download(args.remarkable_raw, remarkable.EXPORT_URL)
        print(f"Downloading {hauts_de_seine.EXPORT_URL}")
        download(args.hds_raw, hauts_de_seine.EXPORT_URL)
    paris_rows, report = clean(read_rows(args.raw), towns)
    print(report)
    gpso_rows, gpso_report = gpso.clean(gpso.read_rows(args.gpso_raw), towns, common_names(paris_rows), _in_coverage)
    gpso_rows, gpso_duplicates = drop_near_duplicates(gpso_rows, paris_rows)
    gpso_report.kept = len(gpso_rows)
    print(f"{gpso_report}; {gpso_duplicates} already in the Paris data")
    hds_records = json.loads(args.hds_raw.read_text())
    hds_rows, hds_details, hds_report = hauts_de_seine.clean(hds_records, towns, _in_coverage)
    hds_rows, hds_details, hds_merged = hauts_de_seine.merge(hds_rows, hds_details, gpso_rows)
    print(f"{hds_report}; {hds_merged} of them are GPSO trees, which become remarkable and take their details")
    rows = sorted(paris_rows + gpso_rows + hds_rows, key=lambda r: r["id"])

    cache = load_wikipedia_cache(args.wikipedia_cache)
    if not args.no_wikipedia_lookup:
        update_wikipedia_cache(rows, cache)
        write_wikipedia_cache(args.wikipedia_cache, cache)
    links = taxon_links(rows, cache)
    remarkable_records = json.loads(args.remarkable_raw.read_text())
    paris_remarkable = {row["id"] for row in paris_rows if row["remarkable"]}
    stories = sorted(remarkable.clean(remarkable_records, paris_remarkable) + hds_details, key=lambda r: r["tree_id"])
    print(
        f"Remarkable trees: {len(remarkable_records)} records read, {len(stories) - len(hds_details)} stories kept "
        f"for the {len(paris_remarkable)} remarkable trees of Paris; {len(hds_details)} Hauts-de-Seine details"
    )
    linked_pairs = {(link["genus"], link["species"]) for link in links}
    linked = sum(1 for r in rows if (r["genus"], r["species"] or "") in linked_pairs)
    print(f"Wikipedia: {len(links)} species/genus links, covering {linked} of {len(rows)} trees")

    new_hash = content_hash(rows, links, stories)
    previous_hash = args.hash_file.read_text().strip() if args.hash_file.exists() else None
    current = int(args.version_file.read_text().strip())
    version = next_version(current, previous_hash, new_hash)

    removed = removed_tree_ids(args.output, rows)
    if removed:
        print(
            f"{len(removed)} trees of the previous data are gone (felled or replaced); "
            "users' favorites of these trees will show as « Retiré des données de la Ville »."
        )
    build_db(rows, latest_schema(args.schema_dir, version), args.output, version, links, stories)
    args.version_file.write_text(f"{version}\n")
    args.hash_file.write_text(f"{new_hash}\n")

    modified = (
        previous_dataset_modified_at(args.meta_file) if args.skip_download else dataset_modified_at(fetch_metadata())
    )
    meta = build_meta(report, version, extracted_at(args.raw), modified, wikipedia_links=len(links))
    previous = json.loads(args.meta_file.read_text()) if args.meta_file.exists() else {}
    previous_gpso = (previous.get("otherSources") or [{}])[0]
    meta["otherSources"] = [
        {
            "id": gpso.SOURCE,
            "datasetModifiedAt": (previous_gpso.get("datasetModifiedAt") if args.skip_download else None)
            or dataset_modified_at(fetch_metadata(gpso.METADATA_URL)),
            "dropped": {
                "invalidCoordinates": gpso_report.invalid_coordinates,
                "outsideCoverage": gpso_report.outside_coverage,
                "stumps": gpso_report.not_trees,
                "alreadyInParisData": gpso_duplicates,
            },
            "extractedAt": extracted_at(args.gpso_raw),
            "license": gpso.LICENSE,
            "recordsKept": len(gpso_rows),
            "recordsRead": gpso_report.total,
            "source": gpso.DATASET_PAGE,
            "sourceExport": gpso.EXPORT_URL,
        },
        {
            "id": remarkable.SOURCE,
            "datasetModifiedAt": (
                next((s.get("datasetModifiedAt") for s in previous.get("otherSources", []) if s.get("id") == remarkable.SOURCE), None)
                if args.skip_download
                else None
            )
            or dataset_modified_at(fetch_metadata(remarkable.METADATA_URL)),
            "extractedAt": extracted_at(args.remarkable_raw),
            "license": remarkable.LICENSE,
            "recordsKept": len(stories),
            "recordsRead": len(remarkable_records),
            "source": remarkable.DATASET_PAGE,
            "sourceExport": remarkable.EXPORT_URL,
        },
        {
            "id": hauts_de_seine.SOURCE,
            "datasetModifiedAt": (
                next(
                    (s.get("datasetModifiedAt") for s in previous.get("otherSources", []) if s.get("id") == hauts_de_seine.SOURCE),
                    None,
                )
                if args.skip_download
                else None
            )
            or dataset_modified_at(fetch_metadata(hauts_de_seine.METADATA_URL)),
            "dropped": {
                "groupsOfTrees": hds_report.groups,
                "outsideCoverage": hds_report.outside_coverage,
                "invalid": hds_report.invalid,
                "mergedIntoGpsoTrees": hds_merged,
            },
            "extractedAt": extracted_at(args.hds_raw),
            "license": hauts_de_seine.LICENSE,
            "recordsKept": len(hds_rows),
            "recordsRead": hds_report.total,
            "source": hauts_de_seine.DATASET_PAGE,
            "sourceExport": hauts_de_seine.EXPORT_URL,
        },
    ]
    meta["treesKept"] = len(rows)
    write_meta(args.meta_file, meta)
    print(f"Extraction {meta['extractedAt']} (dataset modified {modified or 'unknown'}) -> {args.meta_file.name}")

    size_mb = args.output.stat().st_size / 1_000_000
    change = "unchanged" if version == current else f"bumped {current} -> {version}"
    print(f"Wrote {args.output.relative_to(REPO)} ({size_mb:.1f} MB), data version {version} ({change})")
    if report.outside_coverage:
        print("WARNING: some trees are outside GeoBounds.COVERAGE; consider widening it (Kotlin + this script).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
