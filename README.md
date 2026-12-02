# Trees of Paris

[![CI](https://github.com/jinqian/treesofparis/actions/workflows/ci.yml/badge.svg)](https://github.com/jinqian/treesofparis/actions/workflows/ci.yml)

**Arbres de Paris**, an Android app to explore the trees of Paris and its neighbouring towns on a map:
[Google Play](https://play.google.com/store/apps/details?id=fr.arbresdeparis) · [arbresdeparis.fr](https://arbresdeparis.fr)
(with a web map and the Herbier).

- **Carte**: about 254,000 trees: the ~220,000 the City of Paris manages, in Paris and in its sites nearby (cemeteries
  of Pantin, Thiais, Ivry…), the ~32,600 of Grand Paris Seine Ouest's 8 towns (Boulogne-Billancourt to
  Ville-d'Avray), and the ~1,000 remarkable trees of the Hauts-de-Seine, on a calm « Herbier » map, light or dark;
  zoomed out, groups of trees with their count. Show only the remarkable trees (in gold) or one genus (« Tous les
  arbres »), find the tree closest to you, and tap a tree for its sheet: height, girth, flowering calendar, Wikipédia,
  favorite, and « Partager cet arbre » (a link that opens the tree in the app or on arbresdeparis.fr). Remarkable trees
  have their photo, and Paris's their story (« Son histoire »). Exact figures: `android/core/data/trees-db-meta.json`.
- **Herbier** (Paris data): the most planted genera with their leaf drawings, flowering through the year, the remarkable trees,
  ages and arrondissements.
- **Favoris**: the trees you saved, stored only on your device (and in Android's backup). A favorite whose tree left the
  open data stays, marked « Retiré des données de la Ville ».
- **À propos**: contact, data sources and credits, appearance (light, dark or the phone's setting), crash reports
  (asked once, off unless accepted), the open-source projects the app uses.

## Credits

- **Trees:** [Paris Open Data, « Les arbres »](https://opendata.paris.fr/explore/dataset/les-arbres/information/)
  (Ville de Paris, ODbL) and [« Arbres »](https://data.seineouest.fr/explore/dataset/arbres-v2/information/)
  (Grand Paris Seine Ouest, Licence Ouverte 2.0); town boundaries from geo.api.gouv.fr (Licence Ouverte).
- **Remarkable trees:** [Paris Open Data, « Les arbres remarquables »](https://opendata.paris.fr/explore/dataset/arbresremarquablesparis/information/)
  (Ville de Paris, ODbL: stories, and photos loaded from the City's server with their credit; ADR 0009) and
  [« Arbres remarquables »](https://opendata.hauts-de-seine.fr/explore/dataset/fr-229200506-arbres-remarquables/information/)
  (Département des Hauts-de-Seine, Licence Ouverte: trees and photos; ADR 0010). How the datasets are combined and
  refreshed: [`data/README.md`](data/README.md).
- **Flowering months:** the species sheets of the
  [« Guide des Essences de Paris »](https://opendata.paris.fr/explore/dataset/fiches-essences-du-guide-des-essences-de-paris/information/)
  (Ville de Paris, Cerema, 2023, ODbL), listed in `GuideFloweringRepository` and in the app under À propos.
- **Map:** vector tiles from [OpenFreeMap](https://openfreemap.org), in the
  [OpenMapTiles](https://www.openmaptiles.org/) schema, with data © [OpenStreetMap](https://www.openstreetmap.org/copyright)
  contributors (ODbL); drawn with [MapLibre Native](https://maplibre.org) in our own « Herbier » style (ADR 0005).
- **Encyclopedia links:** [Wikipédia](https://fr.wikipedia.org), titles found through [Wikidata](https://www.wikidata.org).
- **Fonts:** [Newsreader](https://github.com/productiontype/Newsreader) and [Inter](https://github.com/rsms/inter)
  (SIL Open Font License 1.1).
- The other open-source libraries are listed in the app (À propos → Bibliothèques open source).

This is a playground project for AI-assisted ("vibe") coding. `CLAUDE.md` describes the architecture and
rules for agents and humans alike.

## Requirements

- JDK 25 (the Gradle toolchain is pinned to 25)
- Android SDK with platform 37 (`compileSdk`/`targetSdk` 37, `minSdk` 26)
- Python 3.11+ (only to refresh the tree data)
- [Lefthook](https://lefthook.dev) for git hooks: `brew install lefthook`

## Setup

```bash
git clone git@github.com:jinqian/treesofparis.git && cd treesofparis
lefthook install                                        # pre-commit + commit-msg hooks
cd android
cp local.properties.example local.properties           # then set sdk.dir, or export ANDROID_HOME
./gradlew assembleDebug
```

Open the `android/` folder in Android Studio and run the `app` configuration on an emulator or device.

## Everyday commands

Gradle commands run in `android/`; the others from the repository root.

| Task | Command |
|------|---------|
| Build | `./gradlew assembleDebug` |
| Unit tests | `./gradlew test` |
| Static analysis + format check | `./gradlew detekt spotlessCheck checkModuleBoundaries` |
| Auto-format | `./gradlew spotlessApply` |
| Data script tests | `python3 -I -m pytest data/tests` |
| Preview the website | `python3 -m http.server --directory website 8000` |
| Refresh tree data | see [`data/README.md`](data/README.md) |

## Project layout

```
android/                the Android app: one Gradle build (open this folder in Android Studio)
  app/                  application, navigation, wiring
  core/domain/          pure Kotlin: models, repository interfaces, use cases
  core/data/            Room databases, repositories, the packaged trees.db
  core/designsystem/    theme and reusable components
  core/map/             provider-neutral map contract
  core/map-maplibre/    MapLibre implementation: OpenFreeMap vector tiles, « Herbier » map style
  feature/{map,herbier,favorites,about}/
  build-logic/          Gradle convention plugins
  config/               Detekt and Robolectric settings
  fastlane/             Google Play listing texts, images and release notes
  RELEASING.md          versioning, release notes, signing, Google Play upload
data/                   dataset update scripts: build android/core/data/…/trees.db, the web map's tree files and the Herbier page
website/                arbresdeparis.fr and its web map, published with GitHub Pages
docs/                   architecture decision records, roadmap
scripts/                commit message check
```

## Continuous integration

GitHub Actions (`.github/workflows/`):

| Workflow | When | What |
|----------|------|------|
| `ci.yml` | pull requests, pushes to `main` | Spotless, Detekt, module boundaries, unit tests, Android lint, debug APK, data script tests, dependency review |
| `pr-title.yml` | pull requests | PR title follows Conventional Commits (PRs are merged with a merge commit, keeping each commit) |
| `claude-code-review.yml` | pull requests | Claude reviews the change for bugs and `CLAUDE.md` compliance (a required check) |
| `claude.yml` | `@claude` in an issue or a PR comment | Claude answers or works on the request |
| `update-data.yml` | twice a month (1st and 15th), or manually | Rebuilds `trees.db` from the open tree datasets and opens a PR when the data changed |
| `pages.yml` | pushes to `main` that touch `website/`, `trees.db` or the site's build scripts, or manually | Builds the web map's files and the Herbier page from `trees.db` and publishes the website to GitHub Pages (see [`website/README.md`](website/README.md)) |
| `release.yml` | `v*` tags, or manually | Builds and signs the App Bundle and uploads it to Google Play as a production draft (see [`android/RELEASING.md`](android/RELEASING.md)) |

Dependabot keeps Gradle, GitHub Actions and Python dev dependencies up to date.

## Contributing

Commits follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/)
(`feat(map): show remarkable trees`). The `commit-msg` hook checks this locally and CI checks PR titles.

Commit subjects become the changelog: [`CHANGELOG.md`](CHANGELOG.md) is generated from them, and
[`android/RELEASING.md`](android/RELEASING.md) describes versioning, release notes and tagging.

## License

[MIT](LICENSE). Vendored agent skills in `.claude/skills/` are Apache 2.0 (Google LLC).
