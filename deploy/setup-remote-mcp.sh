#!/usr/bin/env bash
# Expose the Ambient MCP server to Claude as a remote (OAuth) connector, served
# DIRECTLY from this Mac over Tailscale Funnel — your captured data never touches
# a third server; it goes Mac -> Claude. Installs a LaunchAgent so it persists.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
UV="$(command -v uv)"
PORT="${AMBIENT_MCP_PORT:-8766}"
LA="$HOME/Library/LaunchAgents"
LOGDIR="$HOME/Library/Logs/ambient"
UID_NUM="$(id -u)"
TS="$(command -v tailscale 2>/dev/null || echo /Applications/Tailscale.app/Contents/MacOS/Tailscale)"

mkdir -p "$LA" "$LOGDIR"

# --- 1. Tailscale present + logged in? ---
if [ ! -x "$TS" ] && ! command -v tailscale >/dev/null 2>&1; then
  cat >&2 <<EOF
Tailscale isn't installed. One-time setup:
  1) brew install tailscale          (or get the app at https://tailscale.com/download)
  2) sudo tailscale up               (log in to your tailnet)
  3) Enable HTTPS + Funnel for this node in the admin console:
     https://login.tailscale.com/admin/settings/funnel
Then re-run: make remote-mcp
EOF
  exit 1
fi

DNS="$("$TS" status --json 2>/dev/null \
  | python3 -c "import sys,json;print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))" 2>/dev/null || true)"
if [ -z "$DNS" ]; then
  echo "Not logged in to Tailscale. Run:  sudo tailscale up" >&2; exit 1
fi
ISSUER="https://$DNS"
echo "› Funnel host: $ISSUER"

# --- 2. Install the LaunchAgent for the remote MCP server ---
cat > "$LA/com.ambient.remote-mcp.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.ambient.remote-mcp</string>
  <key>ProgramArguments</key>
  <array>
    <string>$UV</string><string>--directory</string><string>$REPO/brain</string>
    <string>run</string><string>ambient</string><string>mcp</string>
    <string>--http</string><string>--port</string><string>$PORT</string>
    <string>--issuer</string><string>$ISSUER</string>
  </array>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin</string></dict>
  <key>StandardOutPath</key><string>$LOGDIR/remote-mcp.out.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/remote-mcp.err.log</string>
</dict></plist>
PLIST
launchctl bootout "gui/$UID_NUM/com.ambient.remote-mcp" 2>/dev/null || true
for _ in 1 2 3 4 5; do
  launchctl print "gui/$UID_NUM/com.ambient.remote-mcp" >/dev/null 2>&1 || break
  sleep 1
done
if launchctl bootstrap "gui/$UID_NUM" "$LA/com.ambient.remote-mcp.plist" 2>/dev/null; then
  echo "> remote MCP server loaded on :$PORT"
else
  launchctl kickstart -k "gui/$UID_NUM/com.ambient.remote-mcp" 2>/dev/null || true
  echo "> remote MCP server (re)started on :$PORT"
fi

# --- 3. Funnel the port to the public HTTPS host ---
echo "> enabling Tailscale Funnel on :${PORT} ..."
if ! "$TS" funnel --bg "$PORT" 2>/tmp/ts-funnel.err; then
  echo "  Funnel failed: $(cat /tmp/ts-funnel.err)" >&2
  echo "  Enable HTTPS + Funnel in the admin console, then re-run." >&2
  exit 1
fi

# --- 4. Tell the user how to add it in Claude ---
sleep 2 || true
PW="$(grep -ao 'consent passphrase: [a-f0-9-]*' "$LOGDIR/remote-mcp.err.log" 2>/dev/null | tail -1 | sed 's/.*: //')"
cat <<EOF

✅ Ambient is now a remote connector served from your Mac.

Add it in Claude  →  Settings → Connectors → Add custom connector:
   Name:  Ambient
   URL:   $ISSUER/mcp

When Claude opens the authorize page, enter your consent passphrase:
   ${PW:-(see: grep passphrase $LOGDIR/remote-mcp.err.log)}

Then ask:  "Using ambient, what was I just working on?"
EOF
