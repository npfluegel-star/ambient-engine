#!/usr/bin/env bash
# Install the Ambient edit-guardrail as a Claude Code PostToolUse hook (LAW 4: inline backpressure).
# Idempotent + reversible. Fail-open by design — never blocks on unknown filetypes or missing tools.
set -euo pipefail
HOOK="$(cd "$(dirname "$0")" && pwd)/edit-guardrail-hook.py"
chmod +x "$HOOK"
python3 - "$HOOK" <<'PY'
import json, os, sys
hook = sys.argv[1]
p = os.path.expanduser("~/.claude/settings.json")
cfg = json.load(open(p)) if os.path.exists(p) else {}
ptu = cfg.setdefault("hooks", {}).setdefault("PostToolUse", [])
cmd = f"python3 {hook}"
if any(cmd in json.dumps(e) for e in ptu):
    print("• edit-guardrail hook already installed")
else:
    # matcher scopes the hook to the edit tools so it never runs on Read/Bash/etc.
    ptu.append({"matcher": "Edit|Write|MultiEdit", "hooks": [{"type": "command", "command": cmd}]})
    json.dump(cfg, open(p, "w"), indent=2)
    print("✓ edit-guardrail hook installed →", p)
PY
echo "Live on your next Edit/Write. Syntax-checks the edited file (py/json/js/sh); a break is fed back to fix."
