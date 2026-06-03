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
REPO_DIR="$(cd "$ROOT_DIR/.." && pwd)"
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

BUNDLED_PLUGIN_SRC="$REPO_DIR/auto_research/bundled_plugins/social-science-research"
BUNDLED_PLUGIN_DST="$APP/Contents/Resources/BundledPlugins/social-science-research"
if [ -d "$BUNDLED_PLUGIN_SRC" ]; then
    mkdir -p "$(dirname "$BUNDLED_PLUGIN_DST")"
    rsync -a --delete \
        --exclude='.git' \
        --exclude='.DS_Store' \
        --exclude='quality_reports' \
        --exclude='manuscripts' \
        --exclude='output' \
        --exclude='scripts' \
        --exclude='skills-eval-workspace' \
        --exclude='__pycache__' \
        "$BUNDLED_PLUGIN_SRC/" "$BUNDLED_PLUGIN_DST/"
    python3 - "$BUNDLED_PLUGIN_DST" <<'PY'
import hashlib, json, sys
from datetime import datetime, timezone
from pathlib import Path

root = Path(sys.argv[1])
h = hashlib.sha256()
for path in sorted(p for p in root.rglob("*") if p.is_file()):
    rel = path.relative_to(root).as_posix()
    if path.name in {".DS_Store", "auto_research_bundle.json"} or ".git" in path.parts:
        continue
    h.update(rel.encode())
    h.update(b"\0")
    h.update(path.read_bytes())
    h.update(b"\0")
manifest_path = root / ".claude-plugin" / "plugin.json"
plugin = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
payload = {
    "schema_version": 1,
    "name": "social-science-research",
    "canonical_provider": "claude",
    "plugin_version": plugin.get("version", "unknown"),
    "origin_path": "/Users/kevin/Developer/2026/social-science-research",
    "origin_branch": "main",
    "origin_commit": "b2e996e",
    "tree_hash": h.hexdigest(),
    "vendored_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    "included_hidden_skills": [".claude/skills/deep-audit/SKILL.md"],
    "excluded_paths": [".DS_Store", "quality_reports/", "manuscripts/", "output/", "scripts/", "skills-eval-workspace/", "__pycache__/"],
}
(root / "auto_research_bundle.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
PY
fi

# Ad-hoc sign so launching from Finder/`open` works without Gatekeeper friction
codesign --force --sign - "$APP" >/dev/null 2>&1 || true

echo ""
echo "Built: $APP"
echo "Run:   open '$APP'"
