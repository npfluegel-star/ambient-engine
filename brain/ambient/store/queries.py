"""Read-only queries backing the MCP tools.

Captured event timestamps (`events.ts`) are written by the agent in UTC with a
trailing 'Z', so lexical string comparison is a valid time ordering. Window
boundaries are therefore computed as UTC ISO-8601 'Z' strings.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# The user's display timezone. Storage stays UTC (iso_z); ALL human-facing date/time display +
# local-day/hour gating is anchored to Pacific explicitly, so it's correct regardless of
# what the machine's system timezone is set to (e.g. while traveling).
PACIFIC = ZoneInfo("America/Los_Angeles")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def local(dt: datetime) -> datetime:
    """Convert any aware datetime to Pacific (the user's display tz)."""
    return dt.astimezone(PACIFIC)


def to_pacific(iso: str) -> datetime:
    """Parse a stored UTC ISO-Z string into a Pacific-local datetime."""
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(PACIFIC)


def pacific_date(iso: str) -> str:
    """A stored UTC timestamp -> its Pacific calendar date 'YYYY-MM-DD' (for display)."""
    return to_pacific(iso).strftime("%Y-%m-%d")


def iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(minutes: float) -> str:
    return iso_z(utc_now() - timedelta(minutes=minutes))


def latest_event(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM events ORDER BY ts DESC LIMIT 1"
    ).fetchone()


def events_in_window(conn: sqlite3.Connection, since_iso: str,
                     limit: int = 50) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM events WHERE ts >= ? ORDER BY ts DESC LIMIT ?",
        (since_iso, limit),
    ).fetchall()


def app_time_in_window(conn: sqlite3.Connection, since_iso: str) -> list[sqlite3.Row]:
    """Per-app ACTIVE minutes from non-overlapping session wall-clock (bounded by
    the window — unlike raw dwell, which inflates across idle) + session count."""
    return conn.execute(
        "SELECT app_name, COUNT(*) AS sessions, "
        "SUM((julianday(end_ts) - julianday(start_ts)) * 1440) AS minutes "
        "FROM sessions WHERE end_ts >= ? AND app_name IS NOT NULL "
        "GROUP BY app_name ORDER BY minutes DESC",
        (since_iso,),
    ).fetchall()


def sessions_in_window(conn: sqlite3.Connection, since_iso: str,
                       min_dwell: int = 0, limit: int = 400) -> list[sqlite3.Row]:
    """Labeled activity sessions overlapping the window, oldest-first — the coarse
    timeline for whole-day recall (vs the recent-first raw events query above)."""
    return conn.execute(
        "SELECT id, start_ts, end_ts, app_name, action, entity_id, dwell_seconds "
        "FROM sessions WHERE end_ts >= ? AND dwell_seconds >= ? "
        "ORDER BY start_ts LIMIT ?",
        (since_iso, min_dwell, limit),
    ).fetchall()


def distinct_active_apps(conn: sqlite3.Connection, since_iso: str) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT app, app_name,
               MAX(ts) AS last_active,
               SUM(dwell_seconds) AS dwell_total
        FROM events
        WHERE ts >= ? AND app IS NOT NULL
        GROUP BY app
        ORDER BY last_active DESC
        """,
        (since_iso,),
    ).fetchall()


def fts_search(conn: sqlite3.Connection, query: str, limit: int = 20,
               since_iso: str | None = None) -> list[sqlite3.Row]:
    sql = """
        SELECT e.*,
               snippet(events_fts, 0, '[', ']', '…', 12) AS snippet
        FROM events_fts
        JOIN events e ON e.rowid_alias = events_fts.rowid
        WHERE events_fts MATCH ?
        {since}
        ORDER BY rank
        LIMIT ?
    """.format(since="AND e.ts >= ?" if since_iso else "")
    params: tuple = (query, since_iso, limit) if since_iso else (query, limit)
    try:
        return conn.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        # Malformed FTS query (e.g. stray operators) -> no hits rather than error.
        return []


def enrichments_in_window(conn: sqlite3.Connection, start_iso: str,
                          end_iso: str) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM enrichments
        WHERE kind = 'calendar_event'
          AND start <= ? AND COALESCE("end", start) >= ?
        ORDER BY start
        """,
        (end_iso, start_iso),
    ).fetchall()


def enrichments_for_entity(conn: sqlite3.Connection, entity: str,
                           since_iso: str) -> list[sqlite3.Row]:
    like = f"%{entity}%"
    return conn.execute(
        """
        SELECT * FROM enrichments
        WHERE kind = 'calendar_event' AND start >= ?
          AND (title LIKE ? OR attendees LIKE ?)
        ORDER BY start DESC
        """,
        (since_iso, like, like),
    ).fetchall()


def active_entities(conn: sqlite3.Connection, since_iso: str) -> list[str]:
    rows = conn.execute(
        """
        SELECT en.canonical, MAX(e.ts) AS last_ts
        FROM events e JOIN entities en ON en.id = e.entity_id
        WHERE e.ts >= ? AND e.entity_id IS NOT NULL
        GROUP BY en.id
        ORDER BY last_ts DESC
        """,
        (since_iso,),
    ).fetchall()
    return [r["canonical"] for r in rows]


def events_for_entity(conn: sqlite3.Connection, entity_id: int, since_iso: str,
                      limit: int = 50) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM events WHERE entity_id = ? AND ts >= ? "
        "ORDER BY ts DESC LIMIT ?",
        (entity_id, since_iso, limit),
    ).fetchall()


def latest_catch(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM catches ORDER BY created_at DESC LIMIT 1"
    ).fetchone()


def catch_by_id(conn: sqlite3.Connection, catch_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM catches WHERE catch_id = ?", (catch_id,)
    ).fetchone()
