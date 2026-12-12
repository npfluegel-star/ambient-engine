"""Goal auto-proposer (Autonomous Loop, Phase 2) — the brain proposes its own work for the user to approve.

Mines three MEASURED signals the system already computes and maps each to a candidate goal deposited in the
goal_inbox (deduped, the user-approved before it can enter the loop):
  - engine.friction   → automatable repeated toil ("automate this recurring command/intent")
  - engine.ceiling    → endorsed-but-under-executed frontier moves ("go bigger: apply this technique")
  - engine.violations → recurring gate-failed rule-violations ("mechanize this rule into a hook")

Each source is fail-OPEN in isolation (a broken/empty source doesn't sink the others); the alignment gate is the
human approval downstream, not this proposer. Model-free — it only maps existing candidate rows to goal titles.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ambient.store import goal_inbox


def _friction_goals(conn: sqlite3.Connection, top: int) -> int:
    from ambient.engine import friction
    n = 0
    for c in friction.scan(conn, top=top) or []:
        title = f"Automate recurring {c.get('kind', 'toil')}: {c.get('pattern_text', '')[:80]}"
        detail = (f"Seen {c.get('count')}× (~{c.get('est_minutes')} min saved). "
                  f"Suggested: {c.get('suggested_fix', '')}. Example: {c.get('example', '')}")
        if goal_inbox.propose(conn, "friction", f"friction:{c.get('signature')}", title, detail,
                              float(c.get("score", 0))) is not None:
            n += 1
    return n


def _ceiling_goals(conn: sqlite3.Connection) -> int:
    from ambient.engine import ceiling
    n = 0
    for m in ceiling.digest(conn) or []:
        move = m.get("frontier_move") or m.get("technique") or ""
        if not str(move).strip():
            continue
        title = f"Frontier move: apply '{str(move)[:80]}' where you under-execute it"
        detail = f"Ceiling signal — endorsed but under-used. {m.get('rationale') or m.get('why') or ''}"
        if goal_inbox.propose(conn, "ceiling", f"ceiling:{move}", title, detail,
                              float(m.get("score", 1.0) or 1.0)) is not None:
            n += 1
    return n


def _violation_goals(conn: sqlite3.Connection, top: int) -> int:
    from ambient.engine import violations
    n = 0
    for v in violations.scan(conn, top=top) or []:
        if not v.get("mechanizable"):
            continue                                         # only propose the ones that can become a deterministic hook
        title = f"Mechanize rule into a hook: {str(v.get('principle_text', ''))[:80]}"
        detail = (f"Gate-failed {v.get('count')}× — a {v.get('hook_kind') or 'deterministic'} hook could enforce it. "
                  f"Example: {v.get('example', '')}")
        if goal_inbox.propose(conn, "violation", f"violation:{v.get('principle_id')}", title, detail,
                              float(v.get("score", 0))) is not None:
            n += 1
    return n


def propose(conn: sqlite3.Connection, top: int = 10) -> dict[str, Any]:
    """Mine all three sources → deposit candidate goals in the inbox (deduped). Each source is independently
    fail-open. Returns {proposed: {friction, ceiling, violation}, pending} — the current pending queue for the user."""
    counts = {}
    for name, fn in (("friction", lambda: _friction_goals(conn, top)),
                     ("ceiling", lambda: _ceiling_goals(conn)),
                     ("violation", lambda: _violation_goals(conn, top))):
        try:
            counts[name] = fn()
        except Exception as e:  # noqa: BLE001 — one bad source must not sink the others
            counts[name] = f"error: {e!r}"
    return {"proposed": counts, "pending": goal_inbox.pending(conn)}
