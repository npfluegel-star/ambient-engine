#!/usr/bin/env bash
# Install the Ambient PostCompact re-anchor hook (LAW 5). Idempotent + reversible. Fail-open by design —
# it only injects a short re-anchor reminder after a compaction; it never blocks or disrupts one.
set -euo pipefail
HOOK="$(cd "$(dirname "$0")" && pwd)/postcompact-hook.py"
chmod +x "$HOOK"
python3 - "$HOOK" <<'PY'
import json, os, sys
hook = sys.argv[1]
p = os.path.expanduser("~/.claude/settings.json")
cfg = json.load(open(p)) if os.path.exists(p) else {}
pc = cfg.setdefault("hooks", {}).setdefault("PostCompact", [])
cmd = f"python3 {hook}"
if any(cmd in json.dumps(e) for e in pc):
    print("• postcompact hook already installed")
else:
    pc.append({"hooks": [{"type": "command", "command": cmd}]})
    json.dump(cfg, open(p, "w"), indent=2)
    print("✓ postcompact hook installed →", p)
PY
echo "Live on your next compaction. Re-anchors: re-read the plan/spec + call dead_ends before the next step."
