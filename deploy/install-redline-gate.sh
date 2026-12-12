#!/usr/bin/env bash
# Install the Ambient redline/standard gate as a Claude Code Stop hook (the floor+ceiling self-check).
# The first citizen of LAW 6's promotion ladder: a recurring, mechanizable violation graduates from a soft
# principle to a harness-enforced hook — this is the enforced rung. Idempotent + reversible. Fail-open:
# the hook never hard-blocks; it reminds once, then lets the session decide fix/surface/proceed.
set -euo pipefail
HOOK="$(cd "$(dirname "$0")" && pwd)/redline-gate-hook.py"
chmod +x "$HOOK"
python3 - "$HOOK" <<'PY'
import json, os, sys
hook = sys.argv[1]
p = os.path.expanduser("~/.claude/settings.json")
cfg = json.load(open(p)) if os.path.exists(p) else {}
stop = cfg.setdefault("hooks", {}).setdefault("Stop", [])
cmd = f"python3 {hook}"
if any(cmd in json.dumps(e) for e in stop):
    print("• redline-gate hook already installed")
else:
    stop.append({"hooks": [{"type": "command", "command": cmd}]})
    json.dump(cfg, open(p, "w"), indent=2)
    print("✓ redline-gate hook installed →", p)
PY
echo "Live on your next Stop. It holds the turn to the user's Standard (floor: redline + ceiling: go-bigger)."
