#!/usr/bin/env bash
# Install the Ambient violations-surface hook (LAW 6, SessionStart). Idempotent + reversible. Fail-open:
# it only nudges the user when a recurring violation is ready to promote to a hook; it never blocks a session.
set -euo pipefail
HOOK="$(cd "$(dirname "$0")" && pwd)/violations-surface-hook.py"
chmod +x "$HOOK"
python3 - "$HOOK" <<'PY'
import json, os, sys
hook = sys.argv[1]
p = os.path.expanduser("~/.claude/settings.json")
cfg = json.load(open(p)) if os.path.exists(p) else {}
ss = cfg.setdefault("hooks", {}).setdefault("SessionStart", [])
cmd = f"python3 {hook}"
if any(cmd in json.dumps(e) for e in ss):
    print("• violations-surface hook already installed")
else:
    ss.append({"hooks": [{"type": "command", "command": cmd}]})
    json.dump(cfg, open(p, "w"), indent=2)
    print("✓ violations-surface hook installed →", p)
PY
echo "Live on your next session start. Nudges you when a recurring violation is ready to promote to a hook."
