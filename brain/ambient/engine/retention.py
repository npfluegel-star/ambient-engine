"""Retention: shrink the privacy footprint of old capture.

Two thresholds (from Settings):
  - text_retention_days: NULL the raw `text` of older events (and drop it from
    the FTS index), keeping metadata + derived embeddings.
  - event_retention_days: DELETE older events entirely (and their FTS/vec rows).
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from ambient.config import Settings
from ambient.store.queries import iso_z, utc_now


def _drop_text_from_fts(conn: sqlite3.Connection, rowid: int,
                        app_name: str | None, window_title: str | None) -> None:
    conn.execute("DELETE FROM events_fts WHERE rowid = ?", (rowid,))
    kept = " ".join(p for p in (app_name, window_title) if p)
    if kept:
        conn.execute("INSERT INTO events_fts(rowid, text) VALUES (?, ?)", (rowid, kept))


def purge(conn: sqlite3.Connection, settings: Settings) -> dict:
    now = utc_now()
    text_cut = iso_z(now - timedelta(days=settings.text_retention_days))
    event_cut = iso_z(now - timedelta(days=settings.event_retention_days))

    # 1) NULL old raw text (for events that survive deletion), and drop it from
    #    the keyword index.
    stale = conn.execute(
        "SELECT rowid_alias, app_name, window_title FROM events "
        "WHERE text IS NOT NULL AND ts < ? AND ts >= ?", (text_cut, event_cut),
    ).fetchall()
    for r in stale:
        conn.execute("UPDATE events SET text = NULL WHERE rowid_alias = ?",
                     (r["rowid_alias"],))
        _drop_text_from_fts(conn, r["rowid_alias"], r["app_name"], r["window_title"])

    # 2) DELETE very old events along with their index rows.
    old = conn.execute(
        "SELECT rowid_alias FROM events WHERE ts < ?", (event_cut,)
    ).fetchall()
    ids = [(r["rowid_alias"],) for r in old]
    if ids:
        conn.executemany("DELETE FROM events_fts WHERE rowid = ?", ids)
        try:
            conn.executemany("DELETE FROM vec_events WHERE rowid = ?", ids)
        except sqlite3.OperationalError:
            pass  # vec table absent
        conn.execute("DELETE FROM events WHERE ts < ?", (event_cut,))

    return {"text_nulled": len(stale), "events_deleted": len(ids)}
