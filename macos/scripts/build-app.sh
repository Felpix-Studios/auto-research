#!/usr/bin/env bash
# Package the SPM build artifact into a real macOS .app bundle.
# Usage:
#   ./scripts/build-app.sh              # debug build (default)
#   ./scripts/build-app.sh release      # release build
set -euo pipefail

CONFIG="${1:-debug}"
case "$CONFIG" in
    debug|release) ;;
    *) echo "Usage: $0 [debug|release]" >&2; exit 2 ;;
esac

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

echo "Building ($CONFIG)..."
swift build -c "$CONFIG"

BIN_DIR="$(swift build --show-bin-path -c "$CONFIG")"
BIN="$BIN_DIR/AutoResearch"
if [ ! -x "$BIN" ]; then
    echo "Build artifact not found at $BIN" >&2
    exit 1
fi

APP="$ROOT_DIR/dist/AutoResearch.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cp "$BIN" "$APP/Contents/MacOS/AutoResearch"
cp "$ROOT_DIR/Info.plist" "$APP/Contents/Info.plist"
if [ -f "$ROOT_DIR/Resources/AutoResearch.icns" ]; then
    cp "$ROOT_DIR/Resources/AutoResearch.icns" "$APP/Contents/Resources/AutoResearch.icns"
fi

# Ad-hoc sign so launching from Finder/`open` works without Gatekeeper friction
codesign --force --sign - "$APP" >/dev/null 2>&1 || true

echo ""
echo "Built: $APP"
echo "Run:   open '$APP'"
