#!/usr/bin/env bash
# Build two independent copies of the same source revision with identical
# OPENSUITE_BUILD and SOURCE_DATE_EPOCH across differing timezones and paths,
# then compare SHA-256 digests of the resulting artifacts.
#
# Usage: tools/verify-reproducible.sh [--with-appimage]
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR"

WITH_APPIMAGE=0
if [ "${1:-}" = "--with-appimage" ]; then
    WITH_APPIMAGE=1
elif [ -n "${1:-}" ]; then
    echo "Usage: tools/verify-reproducible.sh [--with-appimage]" >&2
    exit 1
fi

BUILD_TS="${OPENSUITE_BUILD:-20261206-000000}"
EPOCH="${SOURCE_DATE_EPOCH:-1796515200}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

prepare_copy() {
    local dst="$1"
    mkdir -p "$dst"
    git archive HEAD | tar -x -C "$dst"
    [ -d "$DIR/jdk" ] && ln -s "$DIR/jdk" "$dst/jdk"
    [ -d "$DIR/browser" ] && ln -s "$DIR/browser" "$dst/browser"
    if [ -d "$DIR/engine" ]; then
        cp -a "$DIR/engine" "$dst/engine"
        # Force clean rebuild of opensuitegate inside each isolated workspace.
        rm -f "$dst"/engine/plugin/opensuitegate-*.zap
    fi
}

run_build() {
    local dir="$1" tz="$2"
    (
        cd "$dir"
        export TZ="$tz"
        export OPENSUITE_BUILD="$BUILD_TS"
        export SOURCE_DATE_EPOCH="$EPOCH"
        if [ -d engine ]; then
            ./tools/build-gate.sh engine >/dev/null
        fi
        if [ "$WITH_APPIMAGE" = 1 ]; then
            ./package-appimage.sh >/dev/null
        else
            ./release.sh >/dev/null
        fi
    )
}

echo ">> preparing two independent build trees in $WORK"
prepare_copy "$WORK/build-a"
prepare_copy "$WORK/build-b"

echo ">> running build A (TZ=UTC) and build B (TZ=America/Los_Angeles)"
run_build "$WORK/build-a" "UTC"
run_build "$WORK/build-b" "America/Los_Angeles"

hash_file() {
    { sha256sum "$1" 2>/dev/null || shasum -a 256 "$1"; } | cut -d' ' -f1
}

match=1
check_pair() {
    local label="$1" fa="$2" fb="$3" sa sb
    sa="$(hash_file "$fa")"
    sb="$(hash_file "$fb")"
    printf '  %-28s A=%s  B=%s\n' "$label" "$sa" "$sb"
    if [ "$sa" != "$sb" ]; then
        echo "  DIFF: $label differs"
        match=0
    fi
}

echo
echo "SHA-256 comparison (OPENSUITE_BUILD=$BUILD_TS SOURCE_DATE_EPOCH=$EPOCH):"
if ls "$WORK/build-a"/engine/plugin/opensuitegate-*.zap >/dev/null 2>&1; then
    check_pair "opensuitegate.zap" \
        "$(ls "$WORK/build-a"/engine/plugin/opensuitegate-*.zap | head -1)" \
        "$(ls "$WORK/build-b"/engine/plugin/opensuitegate-*.zap | head -1)"
fi

mkdir -p "$WORK/unz-a" "$WORK/unz-b"
if unzip -p "$WORK/build-a/dist/opensuite_${BUILD_TS}.jar" opensuite/engine/engine.zip > "$WORK/unz-a/engine.zip" 2>/dev/null; then
    unzip -p "$WORK/build-b/dist/opensuite_${BUILD_TS}.jar" opensuite/engine/engine.zip > "$WORK/unz-b/engine.zip"
    check_pair "opensuite/engine/engine.zip" "$WORK/unz-a/engine.zip" "$WORK/unz-b/engine.zip"
fi

check_pair "opensuite_${BUILD_TS}.jar" \
    "$WORK/build-a/dist/opensuite_${BUILD_TS}.jar" \
    "$WORK/build-b/dist/opensuite_${BUILD_TS}.jar"

if [ "$WITH_APPIMAGE" = 1 ]; then
    check_pair "opensuite-x86_64.appimage" \
        "$WORK/build-a/dist/opensuite-x86_64.appimage" \
        "$WORK/build-b/dist/opensuite-x86_64.appimage"
fi

echo
[ "$match" = 1 ] || { echo "Reproducibility check failed." >&2; exit 1; }
echo "Reproducibility check passed: all compared outputs are bit-for-bit identical."
