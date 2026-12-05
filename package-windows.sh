#!/usr/bin/env bash
# Build Open Suite for 64-bit Windows:
#   dist/opensuite-windows-x64.zip   (portable folder)
#   dist/opensuite-windows-x64.msi   (Windows Installer, when WiX is available or --msi is passed)
#
# Both packages carry the same OpenSuite.exe, bundled Java runtime, scan
# engine (inside the release jar), and Chromium browser with chromedriver.
# Neither artifact is digitally signed, so Windows SmartScreen asks once before
# first run (More info > Run anyway).
#
# Run in Git Bash on 64-bit Windows with engine/ and browser/ fetched
# (./fetch-zap.sh, ./fetch-browser.sh). The JDK is fetched if missing.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

if [ "$#" -gt 1 ]; then
    echo "Usage: ./package-windows.sh [--msi|--no-msi]" >&2
    exit 1
fi

WANT_MSI="${OPENSUITE_WINDOWS_MSI:-auto}"
case "${1:-}" in
    --msi) WANT_MSI=1 ;;
    --no-msi) WANT_MSI=0 ;;
    "") ;;
    *) echo "Usage: ./package-windows.sh [--msi|--no-msi]" >&2; exit 1 ;;
esac
case "$WANT_MSI" in
    0|1|auto) ;;
    *) echo "OPENSUITE_WINDOWS_MSI must be 0, 1, or auto, not: $WANT_MSI" >&2; exit 1 ;;
esac

case "$(uname -s)-$(uname -m)" in
    MINGW*-x86_64|MSYS*-x86_64) ;;
    *) echo "Build this in Git Bash on 64-bit Windows." >&2; exit 1 ;;
esac
[ -x "$DIR/jdk/bin/javac" ] || ./fetch-jdk.sh
export JAVA_HOME="$DIR/jdk"
export PATH="$DIR/jdk/bin:$PATH"

ls engine/zap-*.jar >/dev/null 2>&1 || { echo "engine/ is missing. Run ./fetch-zap.sh first." >&2; exit 1; }
if [ ! -f browser/chrome-win/chrome.exe ] || [ ! -f browser/chromedriver.exe ]; then
    echo "browser/ is missing or is not the Windows build. Run ./fetch-browser.sh first." >&2
    exit 1
fi

find_wix() {
    if command -v wix.exe >/dev/null 2>&1; then
        return 0
    fi
    if command -v candle.exe >/dev/null 2>&1 && command -v light.exe >/dev/null 2>&1; then
        return 0
    fi
    local d
    for d in "/c/Program Files (x86)"/WiX\ Toolset*/bin "/c/Program Files"/WiX\ Toolset*/bin; do
        if [ -x "$d/candle.exe" ] && [ -x "$d/light.exe" ]; then
            export PATH="$d:$PATH"
            return 0
        fi
    done
    return 1
}

if [ "$WANT_MSI" = 1 ] && ! find_wix; then
    echo "WiX Toolset (wix.exe or candle.exe/light.exe) is required for --msi." >&2
    exit 1
fi

echo ">> building the self-contained release jar"
./release.sh
JAR="$(ls -t dist/opensuite_*.jar | head -1)"
JARNAME="$(basename "$JAR")"
TS="${JARNAME#opensuite_}"; TS="${TS%.jar}"
# A Windows program version is up to four numbers: 20261203-190612 -> 2026.1203.190612.
VERSION="${TS:0:4}.$((10#${TS:4:4})).$((10#${TS:9:6}))"

OUT="$DIR/build/windows"
rm -rf "$OUT"
mkdir -p "$OUT/in"
cp "$JAR" "$OUT/in/"

echo ">> Java runtime from the bundled JDK"
# As for the AppImage: the whole JDK minus what only development needs. The
# scan engine runs as its own Java process, so bin/java.exe must stay.
cp -a jdk "$OUT/runtime"
rm -rf "$OUT/runtime/lib/src.zip" "$OUT/runtime/include" "$OUT/runtime/demo" \
       "$OUT/runtime/sample" "$OUT/runtime/jmods"

echo ">> jpackage: OpenSuite"
# The same memory rule as the other launchers: half of the machine unless
# Settings > Suite > Performance says otherwise (applied by a restart).
jpackage --type app-image --name OpenSuite --app-version "$VERSION" \
    --input "$OUT/in" --main-jar "$JARNAME" --main-class opensuite.ui.Main \
    --icon icon/opensuite.ico --runtime-image "$OUT/runtime" \
    --java-options "-XX:MaxRAMPercentage=50" --java-options "-XX:+UseG1GC" \
    --java-options "-Xms64m" --java-options "-XX:MinHeapFreeRatio=10" --java-options "-XX:MaxHeapFreeRatio=30" \
    --java-options "-XX:G1PeriodicGCInterval=15000" \
    --vendor "Open Suite" --description "Open Suite" \
    --dest "$OUT"
APP="$OUT/OpenSuite"
[ -f "$APP/OpenSuite.exe" ] || { echo "jpackage did not produce OpenSuite.exe" >&2; exit 1; }

echo ">> adding the browser"
# Open Suite looks for browser/ beside the folder its jar is in, OpenSuite/app.
mkdir -p "$APP/app/browser"
cp -a browser/chrome-win browser/chromedriver.exe "$APP/app/browser/"
# A test program in the snapshot, a third of its size, that nothing here runs.
rm -f "$APP/app/browser/chrome-win/interactive_ui_tests.exe"

echo ">> zip"
mkdir -p dist
rm -f dist/.opensuite-windows-x64.new.zip
# The JDK's own jar tool writes a plain zip (M: no manifest) and is always here.
( cd "$OUT" && jar cfM "$DIR/dist/.opensuite-windows-x64.new.zip" OpenSuite )
mv -f dist/.opensuite-windows-x64.new.zip dist/opensuite-windows-x64.zip
echo "Built dist/opensuite-windows-x64.zip ($(du -h dist/opensuite-windows-x64.zip | cut -f1)), version $TS"

if [ "$WANT_MSI" = 1 ] || { [ "$WANT_MSI" = "auto" ] && find_wix; }; then
    echo ">> jpackage: OpenSuite MSI installer"
    # Windows Installer ProductVersion requires MAJOR.MINOR.BUILD in [0..255].[0..255].[0..65535].
    # Map TS (YYYYMMDD-HHMMSS) monotonically to the exact second:
    #   MAJOR = (YYYY - 2026) * 12 + MM      (1..255 through 2047-03)
    #   MINOR = DD * 8 + (HH / 3)            (8..255)
    #   BUILD = (HH % 3) * 3600 + MI * 60 + SS (0..10799)
    YR=$((10#${TS:0:4}))
    MO=$((10#${TS:4:2}))
    DY=$((10#${TS:6:2}))
    HR=$((10#${TS:9:2}))
    MI=$((10#${TS:11:2}))
    SC=$((10#${TS:13:2}))
    MSI_MAJOR=$(( (YR - 2026) * 12 + MO ))
    [ "$MSI_MAJOR" -ge 1 ] || MSI_MAJOR=1
    MSI_MINOR=$(( DY * 8 + (HR / 3) ))
    MSI_BUILD=$(( (HR % 3) * 3600 + MI * 60 + SC ))
    MSI_VERSION="${MSI_MAJOR}.${MSI_MINOR}.${MSI_BUILD}"
    MSI_TMP="$OUT/msi"
    rm -rf "$MSI_TMP"
    mkdir -p "$MSI_TMP"
    jpackage --type msi --name OpenSuite --app-version "$MSI_VERSION" \
        --app-image "$APP" \
        --vendor "Open Suite" --description "Open Suite ($TS)" \
        --win-upgrade-uuid "7e3c9f20-8c34-4b2a-9a61-6f54d8e2c109" \
        --win-menu --win-menu-group "Open Suite" \
        --win-dir-chooser --win-shortcut-prompt \
        --install-dir "OpenSuite" \
        --dest "$MSI_TMP"
    MSI_BUILT="$(find "$MSI_TMP" -maxdepth 1 -name '*.msi' -type f | head -1)"
    [ -f "$MSI_BUILT" ] || { echo "jpackage did not produce an .msi installer" >&2; exit 1; }
    rm -f dist/.opensuite-windows-x64.new.msi
    mv -f "$MSI_BUILT" dist/.opensuite-windows-x64.new.msi
    mv -f dist/.opensuite-windows-x64.new.msi dist/opensuite-windows-x64.msi
    echo "Built dist/opensuite-windows-x64.msi ($(du -h dist/opensuite-windows-x64.msi | cut -f1)), ProductVersion $MSI_VERSION (build $TS)"
else
    echo "Skipping MSI installer (WiX Toolset not found; pass --msi with WiX installed to build it)."
fi

echo
echo "Portable ZIP: unpack dist/opensuite-windows-x64.zip anywhere and run OpenSuite\\OpenSuite.exe."
echo "Unsigned builds prompt Windows SmartScreen once: More info > Run anyway."
