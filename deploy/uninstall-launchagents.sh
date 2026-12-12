#!/usr/bin/env bash
# Stop + remove the Ambient LaunchAgents. Leaves captured data untouched
# (delete ~/Library/Application Support/Ambient yourself to wipe it).
set -euo pipefail

LA="$HOME/Library/LaunchAgents"
UID_NUM="$(id -u)"

for label in com.ambient.agent com.ambient.brain com.ambient.twin com.ambient.retrain; do
  launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null || true
  rm -f "$LA/$label.plist"
  echo "› removed $label"
done

echo "Ambient stopped and unloaded. Captured data left intact."
