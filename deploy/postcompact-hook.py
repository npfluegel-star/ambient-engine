#!/usr/bin/env python3
"""Claude Code PostCompact hook (LAW 5) — re-anchor the session right after a compaction.

Compaction summarizes the transcript, which is exactly when a hard-won constraint or a known dead-end can
silently drop out — and the model then happily re-attempts an approach it already ruled out, or drifts off
the active goal. This hook fires AFTER compaction (verified: PostCompact is the only compaction event that
supports additionalContext injection; PreCompact can only gate) and re-injects a tiny, high-value pointer:
re-read the active plan/spec invariants, and recover the negative-knowledge (call `dead_ends`) before the
next non-trivial step.

Deterministic + fail-open: any error → exit 0, no injection. The payload is intentionally a POINTER, not
content (a few lines) so it re-orients without re-bloating the freshly-compacted window.
"""

import json
import sys

_REMIND = (
    "[Ambient — post-compaction re-anchor] The context was just compacted; a load-bearing constraint or a "
    "known dead-end may have dropped out of context. Before your next non-trivial step:\n"
    "1) Re-read your active plan/spec/CHANGELOG and its invariants (don't re-derive them from the summary).\n"
    "2) Call `dead_ends(<your current task>)` to recover approaches that already failed and WHY — do not "
    "re-attempt a ruled-out approach.\n"
    "3) Re-confirm the current goal and where you left off."
)

try:
    json.load(sys.stdin)          # consume/validate the payload; we re-anchor on every compaction
except Exception:
    sys.exit(0)                   # fail-open — never disrupt a compaction
try:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostCompact", "additionalContext": _REMIND}}))
except Exception:
    pass
sys.exit(0)
