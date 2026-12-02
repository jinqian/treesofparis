# Store artwork

Sources of the Google Play images in `fastlane/metadata/android/fr-FR/images/`, drawn from the launcher icon
(`app/src/main/res/drawable/ic_launcher_foreground.xml`) and the website fonts. Render them with headless Chrome:

```bash
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
"$CHROME" --headless=new --hide-scrollbars --force-device-scale-factor=1 --window-size=512,512 \
  --screenshot="$PWD/fastlane/metadata/android/fr-FR/images/icon.png" "file://$PWD/fastlane/artwork/icon.html"
"$CHROME" --headless=new --hide-scrollbars --force-device-scale-factor=1 --virtual-time-budget=3000 \
  --window-size=1024,500 \
  --screenshot="$PWD/fastlane/metadata/android/fr-FR/images/featureGraphic.png" \
  "file://$PWD/fastlane/artwork/feature-graphic.html"
for n in 1 2 3 4 5 6 7; do
  "$CHROME" --headless=new --hide-scrollbars --force-device-scale-factor=1 --virtual-time-budget=3000 \
    --window-size=1080,1920 \
    --screenshot="$PWD/fastlane/metadata/android/fr-FR/images/phoneScreenshots/$n.png" \
    "file://$PWD/fastlane/artwork/screenshots.html?n=$n"
done
```

The phone screenshots put the captures in `screens/` (1080 × 2424 JPEG) in a phone outline under a French caption;
the captions are in `screenshots.html`. Captures: debug build on an emulator in French, location shared once (so the
map shows « Arbre le plus proche »), demo-mode status bar (`adb shell am broadcast -a com.android.systemui.demo -e
command clock -e hhmm 0941`, and `notifications -e visible false`), a few favourites added by hand, dark mode with
`adb shell cmd uimode night yes`.

A tree link opens its sheet and centres the map on it:
`adb shell am start -a android.intent.action.VIEW -d "'https://arbresdeparis.fr/arbre/?id=<id>'" fr.arbresdeparis.debug`.
The December 2026 captures use the remarkable robinier of the square René-Viviani (`124358`, the map, the night map
and the remarkable sheet) and a horse chestnut of the Jardin médiéval de Cluny (`132548`, the tree sheet); check that
no tree dot sits on the status bar's clock. On recent emulators demo mode may leave other apps' notification icons in
the status bar: snooze them for the session (`adb shell "cmd notification snooze --for 3600000 '<key>'"`, keys from
`adb shell dumpsys notification`). The website's two app screenshots (`website/images/`, 490 × 1100) are the
remarkable sheet and the Herbier captures, scaled down (`sips -z 1100 490`).

| Image | Size | Play Console |
|-------|------|--------------|
| `icon.png` | 512 × 512, full square (Play rounds the corners) | App icon |
| `featureGraphic.png` | 1024 × 500 | Feature graphic |
| `phoneScreenshots/1.png` … `7.png` | 1080 × 1920 | Phone screenshots: map, tree sheet, remarkable tree sheet (« Son histoire »), Herbier, genera, favourites, night |
