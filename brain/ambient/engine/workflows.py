"""Phase 4 — watch & offer: spot work you repeat a lot and PROPOSE templating it.
Proposal only — never auto-runs anything.
"""

from __future__ import annotations

import sqlite3

from ambient.store import queries as q


def repeated_actions(conn: sqlite3.Connection, days: int = 7,
                     min_count: int = 6) -> list[tuple]:
    """Work actions you've done >= min_count times in the window — candidates to
    template/shortcut. Excludes personal. Returns (action, count, category)."""
    rows = conn.execute(
        "SELECT action, category, COUNT(*) n FROM sessions "
        "WHERE action IS NOT NULL AND start_ts >= ? "
        "AND (category IS NULL OR category != 'personal') "
        "GROUP BY action ORDER BY n DESC LIMIT 5",
        (q.ago(days * 24 * 60),),
    ).fetchall()
    return [(r["action"], r["n"], r["category"]) for r in rows if r["n"] >= min_count]
