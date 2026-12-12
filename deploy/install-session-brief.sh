#!/usr/bin/env bash
# Install the Ambient project auto-brief as a Claude Code SessionStart hook.
# Idempotent + reversible (uninstall-session-brief.sh). Fail-open by design.
set -euo pipefail
HOOK="$(cd "$(dirname "$0")" && pwd)/session-brief-hook.py"
chmod +x "$HOOK"
python3 - "$HOOK" <<'PY'
import json, os, sys
hook = sys.argv[1]
p = os.path.expanduser("~/.claude/settings.json")
cfg = json.load(open(p)) if os.path.exists(p) else {}
arr = cfg.setdefault("hooks", {}).setdefault("SessionStart", [])
cmd = f"python3 {hook}"
if any(cmd in json.dumps(e) for e in arr):
    print("• session-brief hook already installed")
else:
    arr.append({"hooks": [{"type": "command", "command": cmd}]})
    json.dump(cfg, open(p, "w"), indent=2)
    print("✓ session-brief hook installed →", p)
PY
echo "Active on your NEXT Claude Code session. Disable: deploy/uninstall-session-brief.sh"
