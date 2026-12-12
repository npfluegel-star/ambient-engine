#!/usr/bin/env python3
"""Claude Code SessionStart hook (LAW 6, AUTO) — surface recurring violations ready to become hooks.

Makes the promotion ladder PASSIVE: instead of the user running /violations, this checks at session start
whether any principle he keeps having to intervene on has crossed the threshold, and if so nudges him to
promote it to a harness-enforced hook. Fires ONCE at session start (not per prompt); runs the scan (a
write) there, off the prompt path. FAILS OPEN — any error/timeout → no injection, never blocks the session.
"""

import json
import os
import subprocess
import sys

_AMBIENT = os.environ.get("AMBIENT_BIN", os.path.expanduser("~/ambient/bin/ambient"))

try:
    json.load(sys.stdin)                        # consume the SessionStart payload
except Exception:
    sys.exit(0)
try:
    out = subprocess.run([_AMBIENT, "violations-scan", "--json"],
                         capture_output=True, text=True, timeout=10).stdout.strip()
    cands = json.loads(out) if out else []
except Exception:
    sys.exit(0)                                # ambient/venv unavailable → fail open
if not cands:
    sys.exit(0)

hookable = [c for c in cands if c.get("mechanizable")]
# The count IS computed (len of the filtered list) — but the PHRASING asserted a promotion path that does
# not exist when the count is 0, and 0 is the live value: every one of the 14 open candidates is
# mechanizable=0, so "0 mechanizable → a deterministic hook" told the user a hook was available when none was.
# Say the true thing in each case rather than bolting a number onto one sentence that only reads correctly
# when it's non-zero. (Same class of fix as engine/prompts.measured_note().)
tail = (f"{len(hookable)} mechanizable → promotable to a deterministic hook" if hookable
        else "NONE are mechanizable — a hook can't enforce these, so the verdict is promote-to-a-rule or no")
lines = [f"[Ambient — LAW 6] {len(cands)} recurring rule-violation(s) await your promote|no verdict "
         f"({tail}). Run /violations to review:"]
for c in cands[:5]:
    tag = "HOOK-ABLE" if c.get("mechanizable") else "needs-rule"
    lines.append(f"- ({tag}) {c.get('count')}× — {(c.get('principle_text') or '')[:60]}")
try:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                             "additionalContext": "\n".join(lines)}}))
except Exception:
    pass
sys.exit(0)
