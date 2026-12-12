"""Per-entity relationship / deal state — the substrate for the radar triggers
(owed follow-ups, cold contacts, zombie deals). Read-only; proposals only.
"""

from __future__ import annotations

import sqlite3

from ambient.store import entities
from ambient.store import queries as q


def entity_states(conn: sqlite3.Connection, lookback_days: int = 60) -> dict:
    """For each non-generic entity touched in the lookback: engagement volume,
    first/last touch, and the most recent meeting about it."""
    since = q.ago(lookback_days * 24 * 60)
    states: dict = {}
    for r in conn.execute(
        "SELECT entity_id, COUNT(*) n, MIN(ts) first_ts, MAX(ts) last_ts "
        "FROM events WHERE entity_id IS NOT NULL AND ts >= ? GROUP BY entity_id",
        (since,),
    ).fetchall():
        eid = r["entity_id"]
        name = entities.canonical_for(conn, eid)
        if not name or entities.is_generic(name):
            continue  # skip apps/domains/self noise
        m = conn.execute(
            'SELECT MAX("end") AS me FROM enrichments WHERE kind="calendar_event" '
            "AND (title LIKE ? OR attendees LIKE ?)",
            (f"%{name}%", f"%{name}%"),
        ).fetchone()
        states[eid] = {
            "entity_id": eid, "name": name, "events": r["n"],
            "first_ts": r["first_ts"], "last_ts": r["last_ts"],
            "last_meeting_end": m["me"] if m else None,
        }
    return states
