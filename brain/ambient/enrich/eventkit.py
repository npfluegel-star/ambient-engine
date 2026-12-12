"""Ingest EventKit calendar records (emitted by the macOS agent through the
spool) into the `enrichments` table — the same structured calendar store the API
pollers populate, so triggers + MCP consume them unchanged.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ambient.store import enrichments


def ingest(conn: sqlite3.Connection, raw: dict[str, Any]) -> bool:
    """Upsert one `calendar_event` record. Returns True if applied, else False
    (malformed records are skipped, not raised, so the tailer keeps advancing)."""
    cal_id = raw.get("id")
    start = raw.get("start")
    if not cal_id or not start:
        return False
    attendees = raw.get("attendees")
    if not isinstance(attendees, list):
        attendees = []
    enrichments.upsert(conn, {
        "id": cal_id,
        "source": raw.get("source") or "eventkit",
        "kind": "calendar_event",
        "title": raw.get("title"),
        "start": start,
        "end": raw.get("end"),
        "attendees": attendees,
        "organizer": raw.get("organizer"),
        "location": raw.get("location"),
        "body_preview": raw.get("body_preview") or raw.get("bodyPreview"),
        "entity_id": None,  # resolved on the read side, as the pollers do
    })
    return True
