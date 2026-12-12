#!/usr/bin/env bash
# Remove the Ambient session-brief SessionStart hook from Claude Code settings.
set -euo pipefail
python3 - <<'PY'
import json, os
p = os.path.expanduser("~/.claude/settings.json")
if not os.path.exists(p):
    raise SystemExit(0)
cfg = json.load(open(p))
arr = cfg.get("hooks", {}).get("SessionStart", [])
kept = [e for e in arr if "session-brief-hook" not in json.dumps(e)]
if kept:
    cfg["hooks"]["SessionStart"] = kept
elif "hooks" in cfg:
    cfg["hooks"].pop("SessionStart", None)
json.dump(cfg, open(p, "w"), indent=2)
print("✓ session-brief hook removed")
PY
