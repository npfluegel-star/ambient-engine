"""Trigger evaluator: scan the store and emit catches — REDESIGNED (v2).

The v1 system had 24 triggers and ~11% precision (22 acted / 197 resolved). The
two reactive triggers (meeting_reentry, entity_reentry) dominated the volume:
they fired on *any* entity_id — including apps, one-off window titles, and system
junk — telling you things you already knew ("back on X"). That was the noise.

v2 is a deliberate, higher-signal decision framework. See docs/CATCH-REDESIGN.md.

Design principles applied here:
  1. FEWER triggers (8, down from 24), each a distinct, high-signal reason.
  2. ENTITY-KIND GATING: proactive deal/relationship triggers fire only on real
     work entities (entities.is_work_entity) — never apps / system / one-off junk.
  3. FREQUENCY CAPS: per-trigger rolling-24h ceilings (CAPS) so a backlog never
     floods the queue; digests are self-capped by once-per-period dedup keys.
  4. HIGHER THRESHOLDS: activation bars raised (more engagement / longer silence)
     so a catch means something.
  5. PROPOSE-ONLY: every catch suggests a draft/action for the user to approve; the
     brain never sends or writes externally.

Public entry points (unchanged signatures — __main__.py depends on them):
  - scan(conn, now)          per tick   — intentionally cheap (no reactive noise)
  - scan_meetings(conn, now) per ~60s    — pre-meeting prep (real meetings only)
  - scan_periodic(conn, now) per ~10min  — digests + relationship radar + review

All catches dedup via a stable `dedup_key` so a catch fires once.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

from ambient.engine import bundle, learn
from ambient.store import catches, entities
from ambient.store import queries as q

# --- Meeting prep -----------------------------------------------------------
PREP_LEAD_MIN = 12          # surface a meeting-prep catch this many min before start

# --- Digests (time-anchored, once per period) -------------------------------
BRIEFING_HOUR = 7           # earliest local hour to surface the morning briefing
EVENING_HOUR = 18           # earliest local hour for the end-of-day review

# --- "Left it open" (used only to enrich the briefing, not a standalone catch)
OPEN_ENGAGE_SECONDS = 900   # deep engagement = >=15 min cumulative dwell today
OPEN_MIN_AWAY_MIN = 30      # away at least this long to count as "left open"

# --- Follow-up radar (met, no follow-through) -------------------------------
FOLLOWUP_MIN_DAYS = 1       # met at least this long ago
FOLLOWUP_MAX_DAYS = 7       # ...but recently enough to still matter

# --- Relationship / deal drift radar (raised bars vs v1) --------------------
COLD_MIN_EVENTS = 40        # "heavily engaged" threshold (v1: 25)
COLD_DAYS = 14              # gone quiet this long after heavy engagement (v1: 10)
COLD_MAX_DAYS = 60          # don't nag about ancient entities
ZOMBIE_MIN_EVENTS = 60      # lots of cumulative attention, no meeting ever (v1: 50)
ZOMBIE_STALE_DAYS = 21      # no movement this long (v1: 14)

# --- People cadence (external contacts; propose-only; gated OFF by default) --
PERSON_FOLLOWUP_MIN = 1
PERSON_FOLLOWUP_MAX = 7
PERSON_MIN_MEETINGS = 4     # a real relationship, not a one-off (v1: 3)
PERSON_DRIFT_DAYS = 21
PERSON_DRIFT_MAX = 120

# --- Owed-reply radar (iMessage/email metadata; gated OFF by default) -------
OWED_MIN_HOURS = 24         # inbound must be this stale (not a live conversation)
OWED_MAX_DAYS = 14          # ...but not so old it's irrelevant

# ---------------------------------------------------------------------------
# Per-trigger FREQUENCY CAPS — max NEW catches of a type in a rolling 24h. The
# time-anchored digests (daily_briefing/daily_review/weekly_review) are omitted:
# their once-per-period dedup_key is a hard cap of 1 already.
# ---------------------------------------------------------------------------
CAPS = {
    "meeting_prep": 12,        # one per real upcoming meeting; bounded for safety
    "follow_up": 3,            # the top few owed follow-ups, oldest first
    "relationship_drift": 3,   # the few most-overdue relationships
    "owed_reply": 5,           # oldest unreplied first; more surface as you clear
    "decision_review": 2,      # a couple of calibration resurfaces
}


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)


def _quota(conn: sqlite3.Connection, trigger: str, now: datetime) -> int:
    """How many more `trigger` catches we may emit in the current rolling 24h."""
    cap = CAPS.get(trigger)
    if cap is None:
        return 1 << 30  # uncapped
    since = q.iso_z(now - timedelta(hours=24))
    used = conn.execute(
        "SELECT COUNT(*) FROM catches WHERE trigger = ? AND created_at >= ?",
        (trigger, since),
    ).fetchone()[0]
    return max(0, cap - used)


def _entity_for_meeting(conn: sqlite3.Connection, m: sqlite3.Row) -> int | None:
    if m["entity_id"] is not None:
        return m["entity_id"]
    return entities.find_by_text(conn, m["title"] or "")


# ===========================================================================
# Meeting prep — actionable, time-anchored, only for real meetings.
# ===========================================================================
def scan_meeting_prep(conn: sqlite3.Connection, now: datetime) -> list[str]:
    """Surface a prep brief ~PREP_LEAD_MIN before each upcoming meeting starts.
    Skips titleless holds and (self-only) solo blocks — a prep with no counterpart
    is noise. Capped by CAPS['meeting_prep']."""
    quota = _quota(conn, "meeting_prep", now)
    if quota <= 0:
        return []
    lo, hi = q.iso_z(now), q.iso_z(now + timedelta(minutes=PREP_LEAD_MIN))
    emitted: list[str] = []
    for m in conn.execute(
        'SELECT id, title, start, "end", attendees, source, entity_id '
        'FROM enrichments WHERE kind="calendar_event" AND start > ? AND start <= ? '
        'ORDER BY start',
        (lo, hi),
    ).fetchall():
        if len(emitted) >= quota:
            break
        title = (m["title"] or "").strip()
        mtg = bundle.meeting_dict(m)
        eid = _entity_for_meeting(conn, m)
        # Gate: a prep is worth it only if there's something to prep FOR — a known
        # deal entity, or at least one external attendee. A titleless solo hold isn't.
        if not title or (eid is None and len(mtg["attendees"]) == 0):
            continue
        start_hhmm = (m["start"] or "")[11:16]
        if eid is not None:
            b = bundle.build(
                conn, trigger="meeting_prep", entity_id=eid,
                headline=f"Prep: {title}",
                rationale=f"Starts {start_hhmm}Z · {len(mtg['attendees'])} attendee(s).",
                window_from=m["start"], window_to=m["end"] or m["start"], meetings=[mtg])
            b["suggested_prompt"] = (
                f"Prep me for '{title}' starting shortly: who's attending, my recent "
                f"history with them, any open threads, and a suggested agenda.")
        else:
            b = {
                "catch_id": str(uuid.uuid4()), "trigger": "meeting_prep",
                "headline": f"Prep: {title}", "entity": None,
                "rationale": f"Starts {start_hhmm}Z · {len(mtg['attendees'])} attendee(s).",
                "window": {"from": m["start"], "to": m["end"] or m["start"]},
                "related_meetings": [mtg],
                "suggested_prompt": (
                    f"Prep me for '{title}' starting shortly — attendees, any context "
                    f"you can find on them, and a suggested agenda."),
                "summary": f"Upcoming: {title}", "status": "new", "schema_v": 1,
            }
        cid = catches.insert(conn, b, eid, dedup_key=f"meeting_prep:{m['id']}")
        if cid:
            emitted.append(cid)
    return emitted


# ===========================================================================
# Daily briefing — one glanceable "your day" catch each morning.
# ===========================================================================
def _open_threads(conn: sqlite3.Connection, now: datetime, limit: int = 5) -> list[str]:
    """Work-entities you engaged deeply earlier today but left ≥30 min ago —
    computed live (v1's noisy standalone dropped_thread catch is gone)."""
    rows = conn.execute(
        "SELECT entity_id, MAX(ts) AS last_ts, SUM(dwell_seconds) AS dwell "
        "FROM events WHERE entity_id IS NOT NULL AND ts >= ? "
        "GROUP BY entity_id HAVING dwell >= ? AND last_ts <= ?",
        (q.iso_z(now - timedelta(hours=12)), OPEN_ENGAGE_SECONDS,
         q.iso_z(now - timedelta(minutes=OPEN_MIN_AWAY_MIN))),
    ).fetchall()
    out: list[str] = []
    for r in rows:
        name = entities.canonical_for(conn, r["entity_id"])
        if name and entities.is_work_entity(conn, r["entity_id"], name):
            out.append(name)
    return out[:limit]


def _todays_meetings(conn: sqlite3.Connection, today: str) -> list[dict]:
    return [
        {"title": m["title"], "start": m["start"], "end": m["end"]}
        for m in conn.execute(
            'SELECT title, start, "end" FROM enrichments '
            'WHERE kind="calendar_event" AND start LIKE ? ORDER BY start',
            (today + "%",),
        ).fetchall()
    ]


def scan_daily_briefing(conn: sqlite3.Connection, now: datetime) -> list[str]:
    """Once per local day (after BRIEFING_HOUR, once you're active): today's
    meetings + what you left open + yesterday's scorecard, with a big-model
    narrative if the nightly batch precomputed one."""
    local_now = now.astimezone(q.PACIFIC)
    if local_now.hour < BRIEFING_HOUR:
        return []
    today = local_now.date().isoformat()
    since_midnight = q.iso_z(now - timedelta(hours=local_now.hour, minutes=local_now.minute))
    if conn.execute("SELECT 1 FROM events WHERE ts >= ? LIMIT 1",
                    (since_midnight,)).fetchone() is None:
        return []  # not active yet today — nothing to brief

    meetings = _todays_meetings(conn, today)
    open_threads = _open_threads(conn, now)
    from ambient.engine import daily_stats, precompute
    yesterday = daily_stats.get_day(
        conn, (local_now.date() - timedelta(days=1)).isoformat())
    narrative = precompute.get_for(conn, today).get("briefing_narrative")
    weekday_name = local_now.strftime("%A")

    payload = {
        "catch_id": str(uuid.uuid4()), "trigger": "daily_briefing",
        "headline": f"Good morning — your {weekday_name}", "entity": None,
        "rationale": (f"{len(meetings)} meeting(s) today; "
                      f"{len(open_threads)} thing(s) you left open."),
        "narrative": narrative,
        "window": {"from": q.iso_z(now), "to": q.iso_z(now)},
        "meetings_today": meetings, "open_threads": open_threads,
        # Measured facts, not a composite score: how much deep work, in how many
        # unbroken stretches, the longest one, and how often work broke for non-work.
        "yesterday": {"time_by_category": yesterday.get("time_by_category"),
                      "deepwork_minutes": yesterday.get("deepwork_minutes"),
                      "deepwork_sessions": yesterday.get("deepwork_sessions"),
                      "longest_block_minutes": yesterday.get("longest_block_minutes"),
                      "longest_block_category": yesterday.get("longest_block_category"),
                      "thrash_count": yesterday.get("thrash_count")},
        "suggested_prompt": (
            "Give me my morning briefing: a quick recap of yesterday (deep-work "
            "minutes, longest unbroken block, where the time went), then today's "
            "meetings and anything I left open — with a drafted next step for each."),
        "summary": narrative or (
            f"Your {weekday_name}: {len(meetings)} meetings, "
            f"{len(open_threads)} open threads."),
        "status": "new", "schema_v": 1,
    }
    cid = catches.insert(conn, payload, None, dedup_key=f"daily_briefing:{today}")
    return [cid] if cid else []


def scan_daily_review(conn: sqlite3.Connection, now: datetime) -> list[str]:
    """Once per local day after EVENING_HOUR: an end-of-day review — where the day
    went by category, focus score, and what's still open."""
    local_now = now.astimezone(q.PACIFIC)
    if local_now.hour < EVENING_HOUR:
        return []
    today = local_now.date().isoformat()
    since_midnight = q.iso_z(now - timedelta(hours=local_now.hour, minutes=local_now.minute))
    if conn.execute("SELECT 1 FROM events WHERE ts >= ? LIMIT 1",
                    (since_midnight,)).fetchone() is None:
        return []

    from ambient.engine import daily_stats
    stats = daily_stats.get_day(conn, today)
    open_threads = _open_threads(conn, now)
    payload = {
        "catch_id": str(uuid.uuid4()), "trigger": "daily_review",
        "headline": f"Your day — {stats.get('deepwork_minutes', 0)} min deep work",
        "entity": None,
        "rationale": (f"{stats.get('active_minutes', 0)} min active, "
                      f"{stats.get('deepwork_minutes', 0)} min deep work across "
                      f"{stats.get('deepwork_sessions', 0)} session(s), longest "
                      f"{stats.get('longest_block_minutes', 0)} min; "
                      f"{len(open_threads)} open thread(s)."),
        "window": {"from": since_midnight, "to": q.iso_z(now)},
        "stats": stats, "open_threads": open_threads,
        "suggested_prompt": (
            "Give me my end-of-day review: where my time went by category, how much "
            "deep work I got and my longest unbroken block, and what's still open — "
            "with a next step for each and what to tee up for tomorrow."),
        "summary": f"Day review: {stats.get('deepwork_minutes', 0)} min deep work, "
                   f"{len(open_threads)} open threads.",
        "status": "new", "schema_v": 1,
    }
    cid = catches.insert(conn, payload, None, dedup_key=f"daily_review:{today}")
    return [cid] if cid else []


def scan_weekly_review(conn: sqlite3.Connection, now: datetime) -> list[str]:
    """Monday-morning weekly review — the honest mirror. Consolidates v1's four
    separate Monday catches (weekly_review / ship_log / prompt_review /
    calibration_scorecard) into ONE digest so Monday isn't a catch flood."""
    local = now.astimezone(q.PACIFIC)
    if local.weekday() != 0 or local.hour < BRIEFING_HOUR:
        return []
    from ambient.engine import weekly
    s = weekly.weekly_summary(conn, days=7)
    if not s:
        return []
    yr, wk, _ = local.isocalendar()
    from ambient.engine import precompute
    narrative = precompute.get_for(conn, local.date().isoformat()).get("weekly_narrative")
    payload = {
        "catch_id": str(uuid.uuid4()), "trigger": "weekly_review",
        "headline": (f"Your week — {s['active_hours']}h active, "
                     f"{s['deepwork_hours']}h deep work"),
        "entity": None,
        "rationale": (f"{s['deepwork_hours']}h deep work · best stretch "
                      f"{s['longest_block_minutes']} min · {s['meeting_hours']}h "
                      f"meetings · top: {', '.join(list(s['time_by_category_pct'])[:3])}."),
        "narrative": narrative,
        "window": {"from": q.iso_z(now - timedelta(days=7)), "to": q.iso_z(now)},
        "review": s,
        "suggested_prompt": (
            "Walk me through last week: where my hours actually went by category "
            "(and vs what I say matters, if set), my deep-work trend and longest "
            "stretches, meeting load, and 2-3 concrete changes for this week."),
        "summary": narrative or (
            f"Weekly review: {s['active_hours']}h active, "
            f"{s['deepwork_hours']}h deep work."),
        "status": "new", "schema_v": 1,
    }
    cid = catches.insert(conn, payload, None, dedup_key=f"weekly_review:{yr}-{wk}")
    return [cid] if cid else []


# ===========================================================================
# Follow-up radar — you met about a deal / person and didn't follow through.
# ===========================================================================
def scan_follow_up(conn: sqlite3.Connection, now: datetime) -> list[str]:
    """Owed follow-ups: a real deal entity you met about but haven't touched since,
    plus (if the people radar is on) external contacts you met recently. ENTITY-KIND
    gated to work entities; capped by CAPS['follow_up'], oldest first."""
    quota = _quota(conn, "follow_up", now)
    if quota <= 0:
        return []
    from ambient.engine import relationships
    today = now.astimezone(q.PACIFIC).date().isoformat()

    # Rank candidate follow-ups by how long they've been sitting (oldest first).
    cands: list[tuple[float, dict]] = []
    for st in relationships.entity_states(conn).values():
        eid, name = st["entity_id"], st["name"]
        if not entities.is_work_entity(conn, eid, name):
            continue
        me = st["last_meeting_end"]
        if not me:
            continue
        me_dt = _parse(me)
        mtg_days = (now - me_dt).days
        last = _parse(st["last_ts"])
        if (FOLLOWUP_MIN_DAYS <= mtg_days <= FOLLOWUP_MAX_DAYS
                and last <= me_dt + timedelta(minutes=30)):
            cands.append((mtg_days, {
                "eid": eid, "name": name, "days": mtg_days, "me": me}))
    cands.sort(key=lambda x: -x[0])

    emitted: list[str] = []
    for _, c in cands[:quota]:
        b = bundle.build(
            conn, trigger="follow_up", entity_id=c["eid"],
            headline=f"Follow up with {c['name']}?",
            rationale=(f"You met about {c['name']} {c['days']}d ago and haven't touched "
                       f"it since. Want to close the loop?"),
            window_from=c["me"], window_to=q.iso_z(now), meetings=[])
        b["suggested_prompt"] = (
            f"I met about {c['name']} {c['days']}d ago and never followed up. Pull the "
            f"context and DRAFT a follow-up in my voice — show it to me, don't send.")
        cid = catches.insert(conn, b, c["eid"],
                             dedup_key=f"follow_up:{c['eid']}:{c['me'][:10]}")
        if cid:
            emitted.append(cid)

    # People follow-ups (calendar cadence) — only if the radar is opted in.
    remaining = quota - len(emitted)
    if remaining > 0:
        emitted += _scan_person_follow_up(conn, now, today, remaining)
    return emitted


def _scan_person_follow_up(conn: sqlite3.Connection, now: datetime, today: str,
                           limit: int) -> list[str]:
    from ambient.config import Settings
    if not Settings.load().relationship_radar:
        return []
    from ambient.engine import people
    emitted: list[str] = []
    for st in people.person_states(conn).values():
        if len(emitted) >= limit:
            break
        days_since = (now - _parse(st["last_met"])).days
        if PERSON_FOLLOWUP_MIN <= days_since <= PERSON_FOLLOWUP_MAX:
            emitted += _person_catch(
                conn, "follow_up",
                headline=f"Follow up with {st['name']}?",
                rationale=f"You met {st['name']} ({st['email']}) {days_since}d ago.",
                st=st, dedup_key=f"follow_up:person:{st['email']}:{st['last_met'][:10]}")
    return emitted


# ===========================================================================
# Relationship / deal drift — a real relationship going quiet. Consolidates v1's
# cold_entity + zombie_deal + person_drift into one kind-gated, capped trigger.
# ===========================================================================
def scan_relationship_drift(conn: sqlite3.Connection, now: datetime) -> list[str]:
    """Deals/relationships you were deep on that have gone quiet. ENTITY-KIND gated;
    higher activation bars than v1; capped by CAPS['relationship_drift']."""
    quota = _quota(conn, "relationship_drift", now)
    if quota <= 0:
        return []
    from ambient.engine import relationships
    today = now.astimezone(q.PACIFIC).date().isoformat()

    cands: list[tuple[int, dict]] = []
    for st in relationships.entity_states(conn).values():
        eid, name = st["entity_id"], st["name"]
        if not entities.is_work_entity(conn, eid, name):
            continue
        days_since = (now - _parse(st["last_ts"])).days
        me = st["last_meeting_end"]
        cold_days = COLD_DAYS / learn.sensitivity(conn, "relationship_drift")
        if st["events"] >= COLD_MIN_EVENTS and cold_days <= days_since <= COLD_MAX_DAYS:
            cands.append((days_since, {
                "st": st, "reason": "cold",
                "rationale": f"You were deep on {name}, then no touch for {days_since}d."}))
        elif (st["events"] >= ZOMBIE_MIN_EVENTS and not me
                and days_since >= ZOMBIE_STALE_DAYS):
            cands.append((days_since, {
                "st": st, "reason": "zombie",
                "rationale": (f"{st['events']} touches on {name}, no meeting, quiet "
                              f"{days_since}d. Push it forward or kill it?")}))
    cands.sort(key=lambda x: -x[0])

    emitted: list[str] = []
    for _, c in cands[:quota]:
        st = c["st"]
        eid, name = st["entity_id"], st["name"]
        b = bundle.build(
            conn, trigger="relationship_drift", entity_id=eid,
            headline=f"You've gone quiet on {name}",
            rationale=c["rationale"],
            window_from=st["first_ts"], window_to=st["last_ts"], meetings=[])
        b["suggested_prompt"] = (
            f"I've gone quiet on {name}. Pull the latest context and DRAFT a re-engage "
            f"note in my voice referencing something real — show it to me, don't send.")
        cid = catches.insert(conn, b, eid,
                             dedup_key=f"relationship_drift:{c['reason']}:{eid}:{today}")
        if cid:
            emitted.append(cid)

    remaining = quota - len(emitted)
    if remaining > 0:
        emitted += _scan_person_drift(conn, now, today, remaining)
    return emitted


def _scan_person_drift(conn: sqlite3.Connection, now: datetime, today: str,
                       limit: int) -> list[str]:
    from ambient.config import Settings
    if not Settings.load().relationship_radar:
        return []
    from ambient.engine import people
    emitted: list[str] = []
    for st in people.person_states(conn).values():
        if len(emitted) >= limit:
            break
        days_since = (now - _parse(st["last_met"])).days
        drift_days = PERSON_DRIFT_DAYS / learn.sensitivity(conn, "relationship_drift")
        if (st["meetings"] >= PERSON_MIN_MEETINGS and st["avg_gap_days"]
                and drift_days <= days_since <= PERSON_DRIFT_MAX
                and days_since > 2 * st["avg_gap_days"]):
            emitted += _person_catch(
                conn, "relationship_drift",
                headline=f"You've gone quiet with {st['name']}",
                rationale=(f"You met {st['name']} ({st['email']}) {st['meetings']}x "
                           f"(usually ~every {st['avg_gap_days']:.0f}d); last was "
                           f"{days_since}d ago."),
                st=st, dedup_key=f"relationship_drift:person:{st['email']}:{today}")
    return emitted


def _person_prompt(name: str, email: str) -> str:
    return (f"Relationship check-in for {name} ({email}). FIRST pull their latest — search "
            f"Harmonic for recent funding/role changes and Affinity for our notes + last "
            f"interaction. THEN draft a short, warm, specific reconnect note in my voice that "
            f"references something real. Show it to me — do NOT send anything.")


def _person_catch(conn: sqlite3.Connection, trigger: str, *, headline: str,
                  rationale: str, st: dict, dedup_key: str) -> list[str]:
    """Build + insert a propose-only person catch (no entity_id; payload built inline)."""
    name, email = st["name"], st["email"]
    payload = {
        "catch_id": str(uuid.uuid4()), "trigger": trigger, "headline": headline,
        "entity": name, "rationale": rationale,
        "person": {"email": email, "name": name, "meetings": st["meetings"],
                   "first_met": st["first_met"], "last_met": st["last_met"]},
        "window": {"from": st["first_met"], "to": st["last_met"]},
        "suggested_prompt": _person_prompt(name, email),
        "summary": rationale, "status": "new", "schema_v": 1,
    }
    cid = catches.insert(conn, payload, None, dedup_key=dedup_key)
    return [cid] if cid else []


# ===========================================================================
# Owed-reply radar — someone messaged you and you haven't replied.
# ===========================================================================
def _owed_prompt(name: str, last_in: str) -> str:
    return (f"{name} messaged you on {q.pacific_date(last_in)} and you haven't replied. Pull "
            f"the thread context, then DRAFT a reply in my voice — short, specific, warm. Show "
            f"it to me. Do NOT send anything.")


def scan_owed_reply(conn: sqlite3.Connection, now: datetime) -> list[str]:
    """Propose a reply to anyone whose last message to you is newer than your last
    reply. READ-ONLY; gated OFF (Settings.comms_radar gates BOTH this and the ingest);
    NEVER sends. Capped by CAPS['owed_reply'], most-overdue first."""
    from ambient.config import Settings
    if not Settings.load().comms_radar:
        return []
    quota = _quota(conn, "owed_reply", now)
    if quota <= 0:
        return []
    from ambient.engine import owed

    due = []
    for st in owed.owed_states(conn).values():
        hours = (now - _parse(st["last_in"])).total_seconds() / 3600
        if OWED_MIN_HOURS <= hours <= OWED_MAX_DAYS * 24:
            due.append((hours, st))
    due.sort(key=lambda x: -x[0])

    emitted: list[str] = []
    for hours, st in due[:quota]:
        days = int(hours // 24)
        ago = f"{days}d" if days else f"{int(hours)}h"
        payload = {
            "catch_id": str(uuid.uuid4()), "trigger": "owed_reply",
            "headline": f"You owe {st['name']} a reply", "entity": st["name"],
            "rationale": f"{st['name']} messaged you {ago} ago and you haven't replied.",
            "person": {"contact_key": st["contact_key"], "name": st["name"],
                       "kind": st["kind"], "last_in": st["last_in"],
                       "last_out": st["last_out"]},
            "window": {"from": st["last_in"], "to": q.iso_z(now)},
            "suggested_prompt": _owed_prompt(st["name"], st["last_in"]),
            "summary": f"Owed reply: {st['name']}.", "status": "new", "schema_v": 1,
        }
        cid = catches.insert(conn, payload, None,
                             dedup_key=f"owed_reply:{st['contact_key']}:{st['last_in'][:10]}")
        if cid:
            emitted.append(cid)
    return emitted


# ===========================================================================
# Decision review — resurface a past deal call to check its outcome (VC calibration).
# ===========================================================================
def _decision_review_prompt(d: dict) -> str:
    why = f" because: {d['rationale']}" if d.get("rationale") else ""
    return (f"Decision review: on {d['created_at'][:10]} you {d['decision']} {d['company']}"
            f"{why}. FETCH the real outcome — search Harmonic for {d['company']}'s funding/"
            f"headcount/status since then, and Affinity for our latest notes. THEN judge "
            f"whether the call held up and call record_decision_outcome(decision_id={d['id']}, "
            f"outcome='<one-line summary>', was_right=<true/false>). Show me your reasoning "
            f"before writing anything.")


def scan_decision_review(conn: sqlite3.Connection, now: datetime) -> list[str]:
    """Resurface a past decision to check its outcome. PROPOSAL ONLY — interactive
    Claude fetches the outcome and writes it back via record_decision_outcome.
    Capped by CAPS['decision_review']."""
    local = now.astimezone(q.PACIFIC)
    if local.hour < BRIEFING_HOUR:
        return []
    quota = _quota(conn, "decision_review", now)
    if quota <= 0:
        return []
    from ambient.store import decisions
    month = local.strftime("%Y-%m")
    emitted: list[str] = []
    for d in decisions.due_for_review(conn):
        if len(emitted) >= quota:
            break
        payload = {
            "catch_id": str(uuid.uuid4()), "trigger": "decision_review",
            "headline": f"How did {d['company']} turn out?", "entity": d["company"],
            "rationale": (f"{d['created_at'][:10]}: you {d['decision']} {d['company']}"
                          + (f" — {d['rationale']}" if d.get("rationale") else "") + "."),
            "decision": {"id": d["id"], "company": d["company"], "decision": d["decision"],
                         "rationale": d.get("rationale"), "created_at": d["created_at"]},
            "window": {"from": d["created_at"], "to": q.iso_z(now)},
            "suggested_prompt": _decision_review_prompt(d),
            "summary": f"Outcome check on your {d['decision']} call: {d['company']}.",
            "status": "new", "schema_v": 1,
        }
        cid = catches.insert(conn, payload, d.get("entity_id"),
                             dedup_key=f"decision_review:{d['id']}:{month}")
        if cid:
            emitted.append(cid)
    return emitted


# ===========================================================================
# Public entry points — signatures unchanged (see __main__.py).
# ===========================================================================
def scan(conn: sqlite3.Connection, now: datetime | None = None) -> list[str]:
    """Per-tick reactive scan. Intentionally a no-op: v1's per-tick reactive
    triggers (meeting_reentry / entity_reentry) were the dominant noise source —
    they told you things you already knew, on any entity including apps. Nothing
    is worth surfacing at second granularity; keeping this cheap IS the fix."""
    return []


def scan_meetings(conn: sqlite3.Connection, now: datetime | None = None) -> list[str]:
    """Frequent (per-minute) pre-meeting prep scan."""
    return scan_meeting_prep(conn, now or q.utc_now())


def scan_periodic(conn: sqlite3.Connection, now: datetime | None = None) -> list[str]:
    """Heavier digest + radar triggers, run on a slower (~10 min) cadence. Kinds
    are backfilled first so the entity-kind gate is grounded."""
    now = now or q.utc_now()
    entities.backfill_kinds(conn)
    return (scan_daily_briefing(conn, now) + scan_daily_review(conn, now)
            + scan_weekly_review(conn, now) + scan_follow_up(conn, now)
            + scan_relationship_drift(conn, now) + scan_owed_reply(conn, now)
            + scan_decision_review(conn, now))
