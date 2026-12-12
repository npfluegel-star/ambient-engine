"""Detect when you were ACTUALLY in a meeting — so it flows into productivity.

Two signals, unioned: (a) a meeting app was frontmost (Granola, Teams, Zoom,
Webex…), and (b) a scheduled calendar event you were PRESENT for (activity near
its window — skips no-shows). Returns merged [start, end] windows that
`daily_stats` overlays as active 'meetings' time.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from ambient.engine.daily_stats import _parse, _z

MEETING_APPS = ("granola", "teams", "zoom", "webex", "around", "google meet")
MEETING_TITLE_HINTS = ("meet -", "meet.google.com", "zoom meeting", "is presenting")
MERGE_GAP_SEC = 300        # meeting spans within 5 min merge into one
PRESENT_PAD_SEC = 300      # activity within 5 min of a calendar event = attended
MIN_WINDOW_SEC = 60        # drop sub-minute windows (a stray meeting-app blip)


def is_meeting_app(app_name: str | None, window_title: str | None = None) -> bool:
    a = (app_name or "").lower()
    if any(m in a for m in MEETING_APPS):
        return True
    t = (window_title or "").lower()
    return any(h in t for h in MEETING_TITLE_HINTS)


def _merge(spans: list[tuple]) -> list[tuple]:
    out: list[list] = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1] + timedelta(seconds=MERGE_GAP_SEC):
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def _calendar_events(conn: sqlite3.Connection, lo: str, hi: str) -> list:
    return conn.execute(
        'SELECT start, "end" FROM enrichments WHERE kind="calendar_event" '
        'AND start < ? AND "end" > ? AND start IS NOT NULL AND "end" IS NOT NULL',
        (hi, lo),
    ).fetchall()


def meeting_windows(conn: sqlite3.Connection, lo: str, hi: str) -> list[tuple]:
    spans: list[tuple] = []

    # (a) periods a meeting app was frontmost.
    cur = None
    for r in conn.execute(
        "SELECT ts, app_name, window_title FROM events WHERE ts >= ? AND ts < ? "
        "AND type IN ('focus_switch','keystroke','screen_ocr','active_tick') ORDER BY ts",
        (lo, hi),
    ).fetchall():
        if is_meeting_app(r["app_name"], r["window_title"]):
            t = _parse(r["ts"])
            if cur and (t - cur[1]).total_seconds() <= MERGE_GAP_SEC:
                cur = (cur[0], t)
            else:
                if cur:
                    spans.append(cur)
                cur = (t, t)
    if cur:
        spans.append(cur)

    # (b) calendar events you were present for.
    lo_dt, hi_dt = _parse(lo), _parse(hi)
    pad = timedelta(seconds=PRESENT_PAD_SEC)
    for m in _calendar_events(conn, lo, hi):
        ms, me = max(_parse(m["start"]), lo_dt), min(_parse(m["end"]), hi_dt)
        if me <= ms:
            continue
        present = conn.execute(
            "SELECT 1 FROM events WHERE ts >= ? AND ts <= ? LIMIT 1",
            (_z(ms - pad), _z(me + pad)),
        ).fetchone()
        if present:
            spans.append((ms, me))

    return [(s, e) for s, e in _merge(spans)
            if (e - s).total_seconds() >= MIN_WINDOW_SEC]


def attended_count(conn: sqlite3.Connection, lo: str, hi: str,
                   windows: list[tuple]) -> int:
    """Scheduled calendar events that overlap a detected meeting window."""
    n = 0
    for m in _calendar_events(conn, lo, hi):
        ms, me = _parse(m["start"]), _parse(m["end"])
        if any(min(me, we) > max(ms, ws) for ws, we in windows):
            n += 1
    return n
