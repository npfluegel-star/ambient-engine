"""The ceiling-gate grounding — the user's endorsed-but-UNDER-EXECUTED frontier moves ("go bigger here").

The CEILING half of the standard-clamp (the floor is engine/redline). Where the redline gate catches work
the user would REJECT (too low), the ceiling catches work that's merely ADEQUATE when a frontier move he
ENDORSES but under-executes was available (not big enough). It never blocks — it nudges "you could go
bigger."

Grounded on `drive_like_me.frontier()` / `mirror.under_used` — MEASURED style-gaps ∩ the Corner playbook
(gap ≥ 0.15 over ≥ 4 applicable sessions). Honest v1: the signal is THIN — mainly the `subagent-fan-out`
gap (the user's #1 stated weakness: "I only fan out 4–5 agents"). It widens as style data accrues. It uses his
OWN endorsed values against his OWN under-execution — never invents a new standard.
"""

from __future__ import annotations

import sqlite3
from typing import Any


def digest(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The endorsed-but-under-executed frontier moves (empty-safe)."""
    try:
        from ambient.engine import mirror
        return (mirror.mirror(conn) or {}).get("under_used", [])
    except Exception:  # noqa: BLE001 — best-effort, like every grounding
        return []


def digest_text(conn: sqlite3.Connection) -> str:
    """The injectable 'go bigger' block. Empty string when there's no under-executed move to nudge on."""
    moves = digest(conn)
    if not moves:
        return ""
    lines = ["the user's frontier moves — things he ENDORSES but UNDER-executes (go BIGGER here, don't settle "
             "for the safe/small version):"]
    for m in moves:
        nudge = m.get("frontier_move") or m.get("technique") or ""
        lines.append(f"- [{m.get('technique')}] (gap {m.get('gap')}) {nudge}")
    return "\n".join(lines)
