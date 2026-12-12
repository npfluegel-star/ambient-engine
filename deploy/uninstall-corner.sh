#!/usr/bin/env bash
# Remove the Corner Stop hook from Claude Code settings + the `corner` shim.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
python3 <<'PY'
import json, os
p = os.path.expanduser("~/.claude/settings.json")
if not os.path.exists(p):
    print("• no settings.json"); raise SystemExit
cfg = json.load(open(p))
hooks = cfg.get("hooks", {})
removed = False
for event in ("Stop", "PreToolUse", "PostToolUse"):
    arr = hooks.get(event, [])
    kept = [e for e in arr if "corner-debrief-hook" not in json.dumps(e)
            and "corner-live-hook" not in json.dumps(e)]
    if len(kept) != len(arr):
        removed = True
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
if removed:
    json.dump(cfg, open(p, "w"), indent=2)
    print("✓ Corner hooks removed (Stop + PreToolUse + PostToolUse)")
else:
    print("• Corner hooks not present")
PY
rm -f "$HOME/.local/bin/corner" && echo "✓ corner shim removed"
echo "Done. (Corner code + state remain; delete ~/Library/Application Support/Ambient/corner.sqlite to reset state.)"
