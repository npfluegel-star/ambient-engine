"""Event repository: idempotent insert + simple queries.

Insert is idempotent on the agent-provided `id` (uuidv7). The FTS row is kept
in sync by rowid so keyword search stays consistent with `events`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ambient.ingest.normalize import fts_text

_INSERT = """
INSERT OR IGNORE INTO events
    (id, ts, type, app, app_name, window_title, text, dwell_seconds,
     prev_app, is_idle, source, schema_v)
VALUES
    (:id, :ts, :type, :app, :app_name, :window_title, :text, :dwell_seconds,
     :prev_app, :is_idle, :source, :schema_v)
"""


def insert_event(conn: sqlite3.Connection, ev: dict[str, Any]) -> bool:
    """Insert a normalized event. Returns True if newly inserted, False if dup."""
    cur = conn.execute(_INSERT, ev)
    if cur.rowcount == 0:
        return False  # duplicate id, ignored
    rowid = conn.execute(
        "SELECT rowid_alias FROM events WHERE id = ?", (ev["id"],)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO events_fts(rowid, text) VALUES (?, ?)",
        (rowid, fts_text(ev)),
    )
    return True


def count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]


def get_by_id(conn: sqlite3.Connection, ev_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM events WHERE id = ?", (ev_id,)).fetchone()


def recent(conn: sqlite3.Connection, limit: int = 50) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,)
    ).fetchall()
