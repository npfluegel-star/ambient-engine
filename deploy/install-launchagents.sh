#!/usr/bin/env bash
# Install + load the Ambient LaunchAgents (brain + capture agent) for the
# current user. Idempotent: re-running rebuilds, rewrites the plists, and
# reloads. User-scoped agents (gui domain) so the menubar + Accessibility work.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
UV="$(command -v uv || true)"
LA="$HOME/Library/LaunchAgents"
LOGDIR="$HOME/Library/Logs/ambient"
APP="$HOME/Applications/AmbientAgent.app"
AGENT_BIN="$APP/Contents/MacOS/AmbientAgent"
SIGN_ID="Ambient Local Signing"
UID_NUM="$(id -u)"

[ -n "$UV" ] || { echo "error: 'uv' not found on PATH" >&2; exit 1; }
mkdir -p "$LA" "$LOGDIR" "$HOME/Applications"

# Ensure the stable signing identity exists (so TCC grants persist across rebuilds).
if ! security find-identity -p codesigning 2>/dev/null | grep -q "$SIGN_ID"; then
  echo "› creating signing identity…"; bash "$REPO/deploy/setup-signing.sh"
fi

echo "› building capture agent (release)…"
( cd "$REPO/agent" && swift build -c release >/dev/null )

echo "› packaging + code-signing AmbientAgent.app…"
mkdir -p "$APP/Contents/MacOS"
cp "$REPO/agent/.build/release/AmbientAgent" "$APP/Contents/MacOS/AmbientAgent"
cp "$REPO/deploy/AmbientAgent.Info.plist" "$APP/Contents/Info.plist"
# Stable identity + identifier => stable designated requirement => TCC grant sticks.
codesign --force --identifier com.ambient.agent --sign "$SIGN_ID" "$APP" 2>&1 \
  | grep -v "replacing existing signature" || true
codesign -dvv "$APP" 2>&1 | grep -E 'Authority|Identifier=' | sed 's/^/    /' || true
echo "› syncing brain deps (connectors + encryption if available)…"
# Try to include the SQLCipher driver (cached after setup-sqlcipher.sh); fall
# back to FileVault-only if it can't build here.
( cd "$REPO/brain" && ( "$UV" sync --extra enrich --extra crypto >/dev/null 2>&1 \
    || "$UV" sync --extra enrich >/dev/null ) )

load_plist () {
  local label="$1" file="$LA/$1.plist"
  # Fully unload any prior instance (modern + legacy), then retry bootstrap
  # while the old job tears down (avoids EIO when the label is still registered).
  launchctl bootout "gui/$UID_NUM/$label" 2>/dev/null || true
  launchctl unload "$file" 2>/dev/null || true
  local i=0
  until launchctl bootstrap "gui/$UID_NUM" "$file" 2>/dev/null; do
    i=$((i + 1))
    [ "$i" -ge 15 ] && { echo "› bootstrap $label failed" >&2; return 1; }
    launchctl print "gui/$UID_NUM/$label" >/dev/null 2>&1 || true  # brief backoff
  done
  echo "› loaded $label"
}

cat > "$LA/com.ambient.brain.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.ambient.brain</string>
  <key>ProgramArguments</key>
  <array>
    <string>$UV</string>
    <string>--directory</string>
    <string>$REPO/brain</string>
    <string>run</string>
    <string>ambient</string>
    <string>brain</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>StandardOutPath</key><string>$LOGDIR/brain.out.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/brain.err.log</string>
</dict>
</plist>
PLIST

cat > "$LA/com.ambient.agent.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.ambient.agent</string>
  <key>ProgramArguments</key>
  <array><string>$AGENT_BIN</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>StandardOutPath</key><string>$LOGDIR/agent.out.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/agent.err.log</string>
</dict>
</plist>
PLIST

# The user-twin: serve the LoRA locally (mlx_lm.server, OpenAI-compatible) so the
# brain can call your fine-tuned model for improve_prompt + catch-relevance.
cat > "$LA/com.ambient.twin.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.ambient.twin</string>
  <key>ProgramArguments</key>
  <array>
    <string>$UV</string>
    <string>--directory</string><string>$REPO/train</string>
    <string>run</string>
    <string>mlx_lm.server</string>
    <string>--model</string><string>mlx-community/Llama-3.2-3B-Instruct-4bit</string>
    <string>--adapter-path</string><string>$REPO/train/adapters</string>
    <string>--host</string><string>127.0.0.1</string>
    <string>--port</string><string>8771</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>StandardOutPath</key><string>$LOGDIR/twin.out.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/twin.err.log</string>
</dict>
</plist>
PLIST

# WEEKLY retrain, Sundays 4am (Weekday 0), power-gated by the wrapper.
# Was nightly until 2026-07-29. ~25 new drive episodes/day against a 1,787-row corpus is a 1.4%
# nightly delta — not enough to justify a 200-iteration LoRA every night. The wrapper trains to
# train/adapters.staging/ and no longer reloads the twin; promotion is train/promote.sh.
cat > "$LA/com.ambient.retrain.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.ambient.retrain</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$REPO/train/retrain-wrapper.sh</string></array>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>4</integer><key>Minute</key><integer>0</integer><key>Weekday</key><integer>0</integer></dict>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>StandardOutPath</key><string>$LOGDIR/retrain.out.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/retrain.err.log</string>
</dict>
</plist>
PLIST

# Nightly batch precompute at 3am (AC-power-gated), before the 4am retrain. Runs the
# big model overnight to cache the day's briefing narrative — free when nobody waits.
cat > "$LA/com.ambient.precompute.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.ambient.precompute</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$REPO/deploy/precompute-wrapper.sh</string></array>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>3</integer><key>Minute</key><integer>0</integer></dict>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>StandardOutPath</key><string>$LOGDIR/precompute.out.log</string>
  <key>StandardErrorPath</key><string>$LOGDIR/precompute.err.log</string>
</dict>
</plist>
PLIST

# Install the Claude Code commands and agents where Claude looks for them.
#
# THIS BLOCK USED TO COPY FOUR NAMED FILES from claude/commands/ and never touched
# deploy/claude-commands/ at all — so nine commands (plan, flower, brace, scout, friction,
# judgment-review, style-review, autoloop, drive-extract) were NEVER installed, and edits to them were
# invisible. Found 2026-07-29 by audit: the live ~/.claude/commands/plan.md was from Jul 13 and still
# carried a prompt-lift claim corrected in the repo that morning, and the live flower.md still asserted
# the merge gate protects `main`. Fixing a file nothing reads is worse than not fixing it, because it
# reads as done.
#
# So: copy EVERY command from BOTH directories, and the agents too. Enumerate, never name.
mkdir -p "$HOME/.claude/commands" "$HOME/.claude/agents"
for d in "$REPO/claude/commands" "$REPO/deploy/claude-commands"; do
  [ -d "$d" ] || continue
  for f in "$d"/*.md; do
    [ -e "$f" ] || continue
    cp "$f" "$HOME/.claude/commands/$(basename "$f")"
    echo "  command: $(basename "$f")"
  done
done
# Agents live in deploy/ as <name>-agent.md and install as <name>.md.
for f in "$REPO"/deploy/*-agent.md; do
  [ -e "$f" ] || continue
  base="$(basename "$f")"
  cp "$f" "$HOME/.claude/agents/${base%-agent.md}.md"
  echo "  agent:   ${base%-agent.md}"
done

load_plist com.ambient.brain
load_plist com.ambient.agent
load_plist com.ambient.twin
load_plist com.ambient.retrain
load_plist com.ambient.precompute

echo
echo "Ambient is now running and will start at login."
echo "  logs:   $LOGDIR/"
echo "  data:   ~/Library/Application Support/Ambient/"
echo "  grant Accessibility to AmbientAgent when prompted (for window titles)."
echo "  stop:   $REPO/deploy/uninstall-launchagents.sh"
