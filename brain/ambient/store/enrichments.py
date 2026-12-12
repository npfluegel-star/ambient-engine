"""Enrichment (calendar) repository — written by connector pollers (M3)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

_UPSERT = """
INSERT INTO enrichments
    (id, source, kind, title, start, "end", attendees, organizer,
     location, body_preview, entity_id)
VALUES
    (:id, :source, :kind, :title, :start, :end, :attendees, :organizer,
     :location, :body_preview, :entity_id)
ON CONFLICT(id) DO UPDATE SET
    title=excluded.title, start=excluded.start, "end"=excluded."end",
    attendees=excluded.attendees, organizer=excluded.organizer,
    location=excluded.location, body_preview=excluded.body_preview,
    entity_id=COALESCE(excluded.entity_id, enrichments.entity_id),
    pulled_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
"""


def upsert(conn: sqlite3.Connection, rec: dict[str, Any]) -> None:
    row = {
        "id": rec["id"],
        "source": rec["source"],
        "kind": rec.get("kind", "calendar_event"),
        "title": rec.get("title"),
        "start": rec.get("start"),
        "end": rec.get("end"),
        "attendees": json.dumps(rec.get("attendees", [])),
        "organizer": rec.get("organizer"),
        "location": rec.get("location"),
        "body_preview": rec.get("body_preview"),
        "entity_id": rec.get("entity_id"),
    }
    conn.execute(_UPSERT, row)


def ended_between(conn: sqlite3.Connection, start_iso: str,
                  end_iso: str) -> list[sqlite3.Row]:
    return conn.execute(
        'SELECT * FROM enrichments WHERE kind="calendar_event" '
        'AND "end" >= ? AND "end" <= ? ORDER BY "end"',
        (start_iso, end_iso),
    ).fetchall()
