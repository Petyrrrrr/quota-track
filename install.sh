#!/bin/bash
# Install Agent Usage as a standalone macOS menu bar app.
#
# macOS privacy protection blocks apps launched from Finder from reading
# ~/Desktop, ~/Documents and ~/Downloads, so the app can't run straight out of
# a checkout in those folders. This copies the code to Application Support,
# builds a venv there, and uses py2app (alias mode) to create
# ~/Applications/Agent Usage.app pointing at that copy.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="${AGENT_USAGE_HOME:-$HOME/Library/Application Support/AgentUsage}"
APP_DIR="${AGENT_USAGE_APP_DIR:-$HOME/Applications}"
APP="$APP_DIR/Agent Usage.app"
# Needs a Python with tkinter (widget.py imports it); the macOS system Python has it.
PYTHON="${PYTHON:-/usr/bin/python3}"

echo "Stopping any running instance..."
pkill -f "Agent Usage.app/Contents/MacOS/Agent Usage" 2>/dev/null || true

echo "Copying code to $DEST"
mkdir -p "$DEST"
rm -f "$DEST"/*.py
cp "$SRC"/*.py "$SRC/icon.png" "$SRC/requirements.txt" "$DEST/"

if [ ! -x "$DEST/.venv/bin/python" ]; then
    echo "Creating virtualenv with $PYTHON"
    "$PYTHON" -m venv "$DEST/.venv"
fi
"$DEST/.venv/bin/pip" install --quiet --disable-pip-version-check -r "$DEST/requirements.txt" py2app

echo "Building $APP"
(cd "$DEST" && rm -rf build dist && .venv/bin/python setup.py py2app --alias > build.log 2>&1) \
    || { echo "py2app build failed, see $DEST/build.log"; exit 1; }
mkdir -p "$APP_DIR"
rm -rf "$APP"
mv "$DEST/dist/Agent Usage.app" "$APP"

echo "Launching..."
open "$APP"
echo "Done. Quit it from its menu; re-run this script after changing the code."
