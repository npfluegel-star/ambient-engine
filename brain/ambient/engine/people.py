"""Relationship intelligence — per-person meeting cadence from calendar attendees.

STRICTLY READ-ONLY: this module only SELECTs from `enrichments` + `events`. It never
writes, never mutates existing rows, and imports no connector. The only thing that ever
gets written is a propose-only catch, by `triggers.scan_person_radar` (gated OFF by
default). It surfaces EXTERNAL relationship drift; correctness guards (below) keep it from
ever nudging about the user himself, teammates, bots, big meetings, or one-off contacts.

`person_states(conn)` returns, per external person the user has ACTUALLY met (was present for)
≥1 small meeting: {email, name, meetings, first_met, last_met, gaps}. Keyed by email; it
never merges two emails into one person (merging risks mis-attribution).
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta

from ambient.config import INTERNAL_DOMAINS, OWNER_EMAILS

SMALL_MEETING = 6            # > this many attendees = a group/all-hands, not a relationship
PRESENT_PAD_SEC = 300        # activity within ±5 min of the event = the user was actually there

# Non-human / automated locals (EXACT local-part match) + clearly-bot substrings + domains.
_ROLE_LOCALS = frozenset((
    "operations", "team", "all", "info", "hello", "support", "admin", "help", "contact",
    "events", "rsvp", "sales", "billing", "accounts", "noreply", "no-reply", "donotreply"))
_BOT_SUBSTR = ("no-reply", "noreply", "do-not-reply", "donotreply", "calendar-invite",
               "notification", "notify", "mailer", "automated")
_BOT_DOMAINS = ("lu.ma", "resource.calendar.google.com", "group.calendar.google.com",
                "calendar.google.com")


def _parse(ts: str) -> datetime:
    from datetime import timezone
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)


def _is_email(s) -> bool:
    return isinstance(s, str) and s.count("@") == 1 and "." in s.rsplit("@", 1)[-1]


def _domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower()


def is_owner(email: str, owners: set[str]) -> bool:
    return email.lower() in owners


def is_internal(email: str) -> bool:
    return _domain(email) in set(INTERNAL_DOMAINS)


def is_bot(email: str) -> bool:
    local = email.split("@", 1)[0].lower()
    dom = _domain(email)
    if dom in _BOT_DOMAINS or any(dom.endswith("." + d) for d in _BOT_DOMAINS):
        return True
    if local in _ROLE_LOCALS:
        return True
    return any(tok in local for tok in _BOT_SUBSTR)


def _owner_set(conn: sqlite3.Connection, events: list) -> set[str]:
    """Self = configured OWNER_EMAILS ∪ the auto-detected most-frequent attendee (a safety
    net so we never nudge the user even if config is stale). Auto-add only if dominant."""
    owners = {e.lower() for e in OWNER_EMAILS}
    counts: dict[str, int] = defaultdict(int)
    for ev in events:
        for a in ev["attendees"]:
            if _is_email(a):
                counts[a.lower()] += 1
    if counts and events:
        top, n = max(counts.items(), key=lambda kv: kv[1])
        if n >= 0.5 * len(events):          # appears in most meetings → that's you
            owners.add(top)
    return owners


def _present(conn: sqlite3.Connection, start: str, end: str) -> bool:
    """Did the user have any activity within ±5min of the event window? (mirrors
    engine/meetings.py — distinguishes 'met' from merely 'was invited')."""
    try:
        lo = _parse(start) - timedelta(seconds=PRESENT_PAD_SEC)
        hi = _parse(end or start) + timedelta(seconds=PRESENT_PAD_SEC)
    except (ValueError, AttributeError):
        return False
    z = "%Y-%m-%dT%H:%M:%fZ"
    return conn.execute(
        "SELECT 1 FROM events WHERE ts >= ? AND ts <= ? LIMIT 1",
        (lo.strftime(z), hi.strftime(z))).fetchone() is not None


def person_states(conn: sqlite3.Connection, lookback_days: int = 180) -> dict:
    """Per EXTERNAL person the user was present with in a small meeting. READ-ONLY."""
    from ambient.store import queries as q

    since = q.iso_z(q.utc_now() - timedelta(days=lookback_days))
    raw = conn.execute(
        'SELECT title, start, "end", attendees FROM enrichments '
        'WHERE kind="calendar_event" AND start >= ? AND attendees IS NOT NULL '
        'ORDER BY start', (since,)).fetchall()
    events = []
    for r in raw:
        try:
            atts = [a for a in json.loads(r["attendees"] or "[]") if _is_email(a)]
        except (json.JSONDecodeError, TypeError):
            continue
        events.append({"title": r["title"], "start": r["start"], "end": r["end"],
                       "attendees": atts})

    owners = _owner_set(conn, events)
    met: dict[str, dict] = {}
    for ev in events:
        if not (1 <= len(ev["attendees"]) <= SMALL_MEETING):   # skip empty + big meetings
            continue
        if not _present(conn, ev["start"], ev["end"]):          # met, not merely invited
            continue
        for a in ev["attendees"]:
            email = a.lower()
            if is_owner(email, owners) or is_internal(email) or is_bot(email):
                continue
            st = met.setdefault(email, {"email": email, "meetings": [], "title": ev["title"]})
            st["meetings"].append(ev["start"])

    out: dict[str, dict] = {}
    for email, st in met.items():
        ts = sorted(_parse(s) for s in st["meetings"])
        gaps = [(ts[i] - ts[i - 1]).days for i in range(1, len(ts))]
        out[email] = {
            "email": email,
            "name": email.split("@", 1)[0].replace(".", " ").title(),  # display only
            "meetings": len(ts),
            "first_met": ts[0].isoformat(),
            "last_met": ts[-1].isoformat(),
            "avg_gap_days": round(sum(gaps) / len(gaps), 1) if gaps else None,
        }
    return out
