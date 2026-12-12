#!/usr/bin/env bash
# Always-on LOCAL Ambient dashboard (no Railway needed). Serves your build stats +
# scorecard at http://127.0.0.1:8770, fed by the brain's local snapshot.json.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
UV="$(command -v uv || true)"
[ -n "$UV" ] || { echo "error: 'uv' not found on PATH" >&2; exit 1; }
LA="$HOME/Library/LaunchAgents"; mkdir -p "$LA"
LOGDIR="$HOME/Library/Logs/Ambient"; mkdir -p "$LOGDIR"
UID_NUM="$(id -u)"
DATA_DIR="$HOME/Library/Application Support/Ambient"
PORT="${AMBIENT_DASH_PORT:-8770}"

cat > "$LA/com.ambient.dashboard.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.ambient.dashboard</string>
  <key>ProgramArguments</key>
  <array>
    <string>$UV</string>
    <string>--directory</string><string>$REPO/dashboard</string>
    <string>run</string>
    <string>uvicorn</string><string>app.main:app</string>
    <string>--host</string><string>127.0.0.1</string>
    <string>--port</string><string>$PORT</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>DATA_DIR</key><string>$DATA_DIR</string>
  </dict>
  <key>StandardOutPath</key><string>$LOGDIR/dashboard.out.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/dashboard.err.log</string>
</dict>
</plist>
PLIST

launchctl bootout "gui/$UID_NUM/com.ambient.dashboard" 2>/dev/null || true
i=0
until launchctl bootstrap "gui/$UID_NUM" "$LA/com.ambient.dashboard.plist" 2>/dev/null; do
  i=$((i + 1)); [ "$i" -ge 15 ] && { echo "bootstrap failed" >&2; break; }
done
echo "✓ Always-on local dashboard → http://127.0.0.1:$PORT"
echo "  (stop: launchctl bootout gui/$UID_NUM/com.ambient.dashboard)"
