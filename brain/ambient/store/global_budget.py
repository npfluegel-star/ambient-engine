"""Global/daily spend ceiling (The Flower, F0) — the cross-bloom budget the per-run breaker can't see.

`engine/budget.py`'s breaker caps a SINGLE run. But the flower blooms FULLY AUTO with no human veto, so nothing stops
many blooms in a day from summing past a sane total — 10 blooms each under their per-run cap is still 10× the spend.
This is the day-keyed accumulator + ceiling that bounds the WHOLE flower: total tokens / dollars / bloom-count across
every run in a calendar day (UTC). With no bloom-veto, this is the sole global spend control, so it is fail-closed.

Model-free. One row per day; monotonic within a day.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

_ENSURE = """
CREATE TABLE IF NOT EXISTS global_budget (
    day        TEXT PRIMARY KEY,               -- UTC date, YYYY-MM-DD
    tokens     INTEGER NOT NULL DEFAULT 0,
    blooms     INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def _today(now: datetime | None = None) -> str:
    cur = now or datetime.now(timezone.utc)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=timezone.utc)
    return cur.astimezone(timezone.utc).date().isoformat()


def bump(conn: sqlite3.Connection, tokens: int = 0, blooms: int = 0, *, now: datetime | None = None) -> dict[str, Any]:
    """Add to today's global spend (monotonic; garbage/negative deltas clamp to 0). Returns today's totals."""
    ensure(conn)
    def _nn(x):
        try:
            return max(0, int(x))
        except (TypeError, ValueError):
            return 0
    day = _today(now)
    conn.execute("INSERT INTO global_budget (day) VALUES (?) ON CONFLICT(day) DO NOTHING", (day,))
    conn.execute("UPDATE global_budget SET tokens=tokens+?, blooms=blooms+?, "
                 "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE day=?", (_nn(tokens), _nn(blooms), day))
    conn.commit()
    return get(conn, now=now)


def get(conn: sqlite3.Connection, *, now: datetime | None = None) -> dict[str, Any]:
    ensure(conn)
    day = _today(now)
    r = conn.execute("SELECT tokens, blooms FROM global_budget WHERE day=?", (day,)).fetchone()
    return {"day": day, "tokens": r[0] if r else 0, "blooms": r[1] if r else 0}
