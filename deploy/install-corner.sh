#!/usr/bin/env bash
# Install the Corner: the session-end debrief as a Claude Code Stop hook, plus the
# `corner` kill-switch shim on PATH. Idempotent + reversible (uninstall-corner.sh).
# Fail-open by design: the hook never blocks or slows a session.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
HOOK="$DIR/corner-debrief-hook.py"
LIVE="$DIR/corner-live-hook.py"
SHIM="$DIR/corner"
chmod +x "$HOOK" "$LIVE" "$SHIM"

# 1) Wire the hooks into ~/.claude/settings.json (idempotent):
#    Stop -> session-end debrief; PreToolUse(Bash)/PostToolUse(Edit|Write) -> live coach.
python3 - "$HOOK" "$LIVE" <<'PY'
import json, os, sys
debrief, live = sys.argv[1], sys.argv[2]
p = os.path.expanduser("~/.claude/settings.json")
cfg = json.load(open(p)) if os.path.exists(p) else {}
hooks = cfg.setdefault("hooks", {})

def ensure(event, cmd, matcher=None):
    arr = hooks.setdefault(event, [])
    if any(cmd in json.dumps(e) for e in arr):
        print(f"• {event} hook already installed"); return False
    entry = {"hooks": [{"type": "command", "command": cmd}]}
    if matcher:
        entry["matcher"] = matcher
    arr.append(entry)
    print(f"✓ {event} hook installed")
    return True

changed = False
changed |= ensure("Stop", f"python3 {debrief}")
changed |= ensure("PreToolUse", f"python3 {live}", matcher="Bash")
changed |= ensure("PostToolUse", f"python3 {live}", matcher="Edit|Write")
if changed:
    json.dump(cfg, open(p, "w"), indent=2)
    print("  → wrote", p)
PY

# 2) Put the `corner` kill switch on PATH.
mkdir -p "$HOME/.local/bin"
ln -sf "$SHIM" "$HOME/.local/bin/corner"
echo "✓ corner CLI → ~/.local/bin/corner"
case ":$PATH:" in
  *":$HOME/.local/bin:"*) : ;;
  *) echo "  ⚠ add ~/.local/bin to PATH to use \`corner\` directly "
     echo "    (or run: $SHIM off)";;
esac

echo
echo "The Corner is live on your NEXT session end."
echo "  kill switch:  corner off   ·   resume: corner on   ·   corner status"
echo "  disable hook: $DIR/uninstall-corner.sh"
