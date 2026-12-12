"""Comms cadence store (Phase B) — per-contact directional message timestamps + a contact
identity map. METADATA ONLY: handle, channel, direction, last_ts, count — NEVER message
bodies. Written solely by enrich/comms.py (read-only ingest, gated OFF by Settings.comms_radar).
The brain's owed-reply trigger only proposes a catch; it never sends.
"""

from __future__ import annotations

import re
import sqlite3

CHANNELS = ("imessage", "email")
DIRECTIONS = ("in", "out")


def norm_phone(s: str) -> str:
    """Normalize a phone string to its last-10 digits (US-centric) so chat.db handles
    (e164, '+1…') and Contacts numbers ('715…', '+1408…') match on the same key."""
    d = re.sub(r"\D", "", s or "")
    return d[-10:] if len(d) >= 10 else d


def contact_key(handle: str) -> str:
    """Stable key for a handle: lowercased email, else normalized phone."""
    h = (handle or "").strip().lower()
    return h if "@" in h else norm_phone(h)


def upsert_contact(conn: sqlite3.Connection, key: str, kind: str,
                   display_name: str | None = None) -> None:
    if not key:
        return
    conn.execute(
        "INSERT INTO contacts(contact_key, kind, display_name) VALUES (?,?,?) "
        "ON CONFLICT(contact_key) DO UPDATE SET "
        "  display_name=COALESCE(excluded.display_name, contacts.display_name), "
        "  updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
        (key, kind, display_name))


def set_cadence(conn: sqlite3.Connection, key: str, channel: str, direction: str,
                last_ts: str | None, count: int) -> None:
    """Recompute-and-replace the per-contact directional cadence (the ingest recomputes
    fresh each pass, so this overwrites rather than accumulates — no double-counting)."""
    if not key or channel not in CHANNELS or direction not in DIRECTIONS:
        return
    conn.execute(
        "INSERT INTO comms(contact_key, channel, direction, last_ts, msg_count) "
        "VALUES (?,?,?,?,?) ON CONFLICT(contact_key, channel, direction) DO UPDATE SET "
        "  last_ts=excluded.last_ts, msg_count=excluded.msg_count, "
        "  updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
        (key, channel, direction, last_ts, int(count)))
