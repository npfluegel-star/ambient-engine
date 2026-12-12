#!/usr/bin/env python3
"""Claude Code Stop hook — the STANDARD gate: floor (redline) + ceiling (go-bigger).

When a session that did real work (edited files) tries to finish, block ONCE with a reminder to check
the output against the user's REDLINE PATTERNS before declaring done. The session calls the `redline_context`
MCP tool (his real intervention patterns, from the Claude-extracted corpus) and honestly checks its last
output: if it matches something he'd push back on (half-measure, unproven claim, slop, wrong approach), it
surfaces '⚠ the user — you might redline this: <why>' and reconsiders; otherwise it finishes silently. Then it
stops again — `stop_hook_active` is set the second time, so we don't loop.

Honest standing: the gate is UNPROVEN. The only reproducible measurement is the live self-check
(`uv run ambient redline-eval`, reproduced 2026-07-29): precision/recall as reported by `ambient redline-eval` (0.273/0.012 when first measured; it ACCRUES as the gate runs, so read the command, never this number) — it surfaced a
warning before 6 of 492 real interventions. An older "~43% recall / ~47% precision, 3x a generic check"
claim was retired: it traces to commit e61057a, which shipped no eval harness, dataset or held-out split,
so it cannot be reproduced. (That offline figure used an independent judge and this one is a self-check —
different measurements — but precision, the metric least sensitive to the low fire rate, is still 0.273 vs
the advertised 0.47.) Deterministic hook (no model, no network); SAFETY: fail-open — any error
or a non-real-work turn → no block, exit 0. Never a hard block; the session decides fix/surface/proceed.
"""

import json
import sys


def _did_real_work(transcript_path: str) -> bool:
    """Did THIS turn (since the user's last real prompt) produce a deliverable (edits/writes)? Scanning the
    WHOLE transcript would fire on every stop once a session has ever edited — the cry-wolf failure. So
    only inspect assistant activity AFTER the last real user prompt (tool_result lines are not prompts)."""
    try:
        lines = open(transcript_path, encoding="utf-8", errors="replace").read().splitlines()
    except Exception:
        return False
    last_prompt = -1
    for idx, line in enumerate(lines):
        if '"type":"user"' in line or '"type": "user"' in line:
            if '"tool_result"' not in line:        # a real prompt, not a tool result
                last_prompt = idx
    for line in lines[last_prompt + 1:]:           # only THIS turn's activity
        if '"Edit"' in line or '"Write"' in line or '"MultiEdit"' in line:
            return True
    return False


_REMIND = (
    "[Ambient — the standard gate: floor + ceiling] Before finishing, hold this work to the user's standard "
    "with BOTH lenses:\n"
    "FLOOR — call `redline_context` and honestly check your LAST output against his redline patterns; if "
    "it matches something he pushes back on (a half-measure, an unproven 'it works' claim, AI slop, the "
    "wrong approach, over-engineering), surface '⚠ you might redline this: <why>' and reconsider.\n"
    "CEILING — call `ceiling_context` and check whether you went BIG ENOUGH; if this wanted a frontier "
    "move he endorses but under-does (esp. a wider subagent fan-out) and you took the safe/small version, "
    "surface '⬆ go bigger here: <why>' and reconsider.\n"
    "Base rate is LOW on both — only flag genuine matches, don't cry wolf.\n"
    "SELF-REFUTE before you surface either flag: try once to prove it SPURIOUS — is there a grounded "
    "reading where this ISN'T a redline / isn't actually timid? Keep only the flag that survives its own "
    "counter (a judge's plausibility isn't correctness). Then you may stop."
)

try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if data.get("stop_hook_active"):        # already checked once this stop → never loop
    sys.exit(0)
tp = data.get("transcript_path")
if tp and _did_real_work(tp):
    try:
        print(json.dumps({"decision": "block", "reason": _REMIND}))
    except Exception:
        pass
sys.exit(0)
