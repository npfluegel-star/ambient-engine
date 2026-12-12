"""Daily work scorecard — the "Whoop for work" rollup over categorized sessions.

Computes, per local day: time-by-category, deep-work minutes (contiguous
same-category blocks >= 15 min), context-switch count, a 0-100 focus score
(share of active time spent in deep work), top entities, and meeting count.
Upserts into `daily_stats` so history banks for trends.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import groupby

from ambient.engine import categories
from ambient.store import entities
from ambient.store.queries import PACIFIC

DEEPWORK_MIN = 15           # a contiguous same-category block >= this = deep work
BRIDGE_SEC = 300            # gap up to 5 min between events still counts as engaged
                            # (static-screen reading/thinking); longer = a real break
BLIP_MIN = 2.0              # a category excursion shorter than this is a blip (a
                            # glance away) and is absorbed, not a real context switch
_LOCAL = PACIFIC               # the user's day boundaries are Pacific, regardless of system tz


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_local() -> str:
    return datetime.now(_LOCAL).date().isoformat()


def _bounds(date_str: str) -> tuple[str, str]:
    d = datetime.fromisoformat(date_str).replace(tzinfo=_LOCAL)
    return _z(d), _z(d + timedelta(days=1))


def _focus_blocks(runs: list[list]) -> list[list]:
    """Smooth same-category runs into focus blocks: a run shorter than BLIP_MIN is
    a momentary excursion (a glance away), so absorb it into the previous block and
    re-coalesce — leaving only sustained category blocks for deep-work + switches."""
    blocks: list[list] = []
    for cat, mins in runs:
        if blocks and mins < BLIP_MIN:
            blocks[-1][1] += mins                  # absorb blip into current block
        elif blocks and blocks[-1][0] == cat:
            blocks[-1][1] += mins
        else:
            blocks.append([cat, mins])
    # absorbing may have left adjacent same-category blocks — coalesce once more.
    merged: list[list] = []
    for cat, mins in blocks:
        if merged and merged[-1][0] == cat:
            merged[-1][1] += mins
        else:
            merged.append([cat, mins])
    return merged


def _work_stretches(runs: list[list]) -> list[dict]:
    """Coalesce runs into stretches, labelling every WORK category as one 'work'
    stretch. Moving building → dealflow → research is work staying work, so it must
    not chop one stretch into three; only 'meetings' or 'personal' bounds it.

    Returns [{label, minutes, by_cat, top_category}] where label is
    'work' | 'meetings' | 'personal'. Deep work is measured over these, NOT over
    per-category blocks — measuring per-category made a long, varied work day look
    like fragmented noise, so the score fell as real output rose.
    """
    def _label(cat: str) -> str:
        return "work" if categories.is_work(cat) else (cat or "research")

    # A run shorter than BLIP_MIN is a glance away: absorb it into the stretch in
    # progress rather than letting it end one.
    smoothed: list[list] = []
    for cat, mins in runs:
        if smoothed and mins < BLIP_MIN:
            smoothed[-1][1].append((cat, mins))
        else:
            smoothed.append([_label(cat), [(cat, mins)]])

    out: list[dict] = []
    for label, parts in smoothed:
        if out and out[-1]["label"] == label:
            cur = out[-1]
        else:
            cur = {"label": label, "minutes": 0.0, "by_cat": defaultdict(float)}
            out.append(cur)
        for cat, mins in parts:
            cur["minutes"] += mins
            cur["by_cat"][cat] += mins

    for s in out:
        s["by_cat"] = dict(s["by_cat"])
        # Attribute a stretch to the category holding most of it — but a 'work'
        # stretch must name a WORK category. Absorbed blips can otherwise leave a
        # work stretch reporting top_category='personal', which reads as a
        # contradiction wherever longest_block_category is surfaced.
        pool = {c: m for c, m in s["by_cat"].items()
                if s["label"] != "work" or categories.is_work(c)} or s["by_cat"]
        s["top_category"] = max(pool, key=lambda c: pool[c])
    return out


def _meeting_overlap(ta: datetime, tb: datetime, windows: list) -> float:
    """Seconds of [ta, tb] that fall inside any meeting window."""
    return sum(max(0.0, (min(tb, me) - max(ta, ms)).total_seconds())
               for ms, me in windows)


def engaged_intervals(conn: sqlite3.Connection, lo: str, hi: str,
                      windows: list | None = None):
    """Yield (app_name, entity_id, category, minutes) for each engaged interval —
    the gap between consecutive activity events that counts as active. Gaps <=
    BRIDGE_SEC are engaged; bigger gaps count only their overlap with a meeting
    window (you're attending, not idle). Time inside a meeting is categorized
    'meetings'."""
    windows = windows or []
    rows = conn.execute(
        "SELECT e.ts, e.app_name, e.entity_id, s.category AS cat "
        "FROM events e LEFT JOIN sessions s ON e.session_id = s.id "
        "WHERE e.ts >= ? AND e.ts < ? AND e.type IN "
        "('focus_switch','keystroke','screen_ocr','active_tick') ORDER BY e.ts",
        (lo, hi),
    ).fetchall()
    out = []
    for a, b in zip(rows, rows[1:]):
        ta, tb = _parse(a["ts"]), _parse(b["ts"])
        gap = (tb - ta).total_seconds()
        if gap <= 0:
            continue
        mtg = _meeting_overlap(ta, tb, windows)
        if gap <= BRIDGE_SEC:
            cat = ("meetings" if mtg >= gap / 2
                   else a["cat"] or categories.categorize(None, a["app_name"]))
            out.append((a["app_name"], a["entity_id"], cat, gap / 60))
        elif mtg > 0:  # a break, except the part spent in a meeting
            out.append((a["app_name"], a["entity_id"], "meetings", mtg / 60))
    return out


def app_active_minutes(conn: sqlite3.Connection, since_iso: str,
                       until_iso: str | None = None) -> list[dict]:
    """Per-app ACTIVE minutes from engaged time (idle-excluded, bounded) — the
    trustworthy replacement for summing raw dwell_seconds."""
    # +1 min so an event in the current second isn't dropped by the `ts < hi` bound.
    until_iso = until_iso or _z(datetime.now(timezone.utc) + timedelta(minutes=1))
    by_app: dict[str, float] = defaultdict(float)
    for app_name, _ent, _cat, mins in engaged_intervals(conn, since_iso, until_iso):
        if app_name:
            by_app[app_name] += mins
    return sorted(({"app": k, "active_minutes": round(v)} for k, v in by_app.items()),
                  key=lambda x: -x["active_minutes"])


def compute_for_day(conn: sqlite3.Connection, date_str: str | None = None) -> dict:
    """Engaged-time scorecard: active time = engaged intervals (gaps <= 5 min, plus
    meeting windows even when you're just listening). Meetings count as active work
    in their own category but not as deep work.
    """
    from ambient.engine import meetings as mtg

    date_str = date_str or today_local()
    lo, hi = _bounds(date_str)
    windows = mtg.meeting_windows(conn, lo, hi)

    by_cat: dict[str, float] = defaultdict(float)
    by_ent: dict[int, float] = defaultdict(float)
    active = 0.0
    runs: list[list] = []  # coalesced same-category runs: [category, minutes]
    for app_name, entity_id, cat, mins in engaged_intervals(conn, lo, hi, windows):
        active += mins
        by_cat[cat] += mins
        if entity_id:
            by_ent[entity_id] += mins
        if runs and runs[-1][0] == cat:
            runs[-1][1] += mins
        else:
            runs.append([cat, mins])

    blocks = _focus_blocks(runs)
    switches = max(0, len(blocks) - 1)

    # Deep work is measured over WORK STRETCHES, not per-category blocks: switching
    # building → dealflow → research is work staying work. Meetings (interactive)
    # and personal time bound a stretch; neither is deep work.
    stretches = _work_stretches(runs)
    deep = [s for s in stretches
            if s["label"] == "work" and s["minutes"] >= DEEPWORK_MIN]
    deepwork = sum(s["minutes"] for s in deep)
    longest = max(deep, key=lambda s: s["minutes"], default=None)
    # Thrash = leaving work for non-work and coming back. Meetings aren't thrash
    # (they're scheduled), so dropping them makes a meeting TRANSPARENT — which must
    # then merge the stretches either side of it. Without the re-coalesce, a
    # work→personal→meeting→personal→work day leaves ['work','personal','personal',
    # 'work'] and reports 0 breaks on a day with a real one.
    chain = [k for k, _ in groupby(s["label"] for s in stretches
                                   if s["label"] != "meetings")]
    thrash = sum(1 for a, b, c in zip(chain, chain[1:], chain[2:])
                 if a == "work" and b == "personal" and c == "work")

    # DEPRECATED: share-of-active-time composite. Kept only so the 14-day trend and
    # existing rows stay readable; nothing human-facing should surface it. It is a
    # ratio, so it fell as the user's real output rose (long days switch more) —
    # measured -0.43 correlation with active minutes. Report the facts above instead.
    focus = round(100 * deepwork / active) if active else 0
    meeting_minutes = round(by_cat.get("meetings", 0))
    meetings_attended = mtg.attended_count(conn, lo, hi, windows)
    meetings = conn.execute(
        "SELECT COUNT(*) FROM enrichments WHERE kind='calendar_event' AND start LIKE ?",
        (date_str + "%",),
    ).fetchone()[0]
    top_entities = []
    for eid, m in sorted(by_ent.items(), key=lambda x: -x[1]):
        name = entities.canonical_for(conn, eid)
        if name and not entities.is_generic(name):  # skip app/domain/self noise
            top_entities.append({"name": name, "minutes": round(m)})
        if len(top_entities) >= 5:
            break

    payload = {
        "date": date_str,
        "active_minutes": round(active),
        "deepwork_minutes": round(deepwork),
        "deepwork_sessions": len(deep),
        "longest_block_minutes": round(longest["minutes"]) if longest else 0,
        "longest_block_category": longest["top_category"] if longest else None,
        "thrash_count": thrash,
        "context_switches": switches,
        "focus_score": focus,
        "meeting_minutes": meeting_minutes,
        "meetings_attended": meetings_attended,
        "meetings_scheduled": meetings,
        "meetings": meetings,
        "time_by_category": {k: round(v) for k, v in
                             sorted(by_cat.items(), key=lambda x: -x[1])},
        "top_entities": top_entities,
    }
    conn.execute(
        "INSERT INTO daily_stats (date, computed_at, active_minutes, "
        "deepwork_minutes, context_switches, focus_score, meetings, "
        "time_by_category, top_entities, payload) VALUES (?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(date) DO UPDATE SET computed_at=excluded.computed_at, "
        "active_minutes=excluded.active_minutes, deepwork_minutes=excluded.deepwork_minutes, "
        "context_switches=excluded.context_switches, focus_score=excluded.focus_score, "
        "meetings=excluded.meetings, time_by_category=excluded.time_by_category, "
        "top_entities=excluded.top_entities, payload=excluded.payload",
        (date_str, _z(datetime.now(timezone.utc)), payload["active_minutes"],
         payload["deepwork_minutes"], switches, focus, meetings,
         json.dumps(payload["time_by_category"]), json.dumps(top_entities),
         json.dumps(payload)),
    )
    return payload


def _is_stale(payload: dict) -> bool:
    """A payload written before deep work was measured over work stretches. Its
    deepwork_minutes carries the old per-category meaning and the newer facts are
    absent entirely — so a reader doing .get() on them lands on None."""
    return "deepwork_sessions" not in payload


def get_day(conn: sqlite3.Connection, date_str: str | None = None) -> dict:
    date_str = date_str or today_local()
    row = conn.execute("SELECT payload FROM daily_stats WHERE date = ?",
                       (date_str,)).fetchone()
    if not row:
        return compute_for_day(conn, date_str)
    payload = json.loads(row["payload"])
    # Recompute on read rather than trusting a backfill to have run: a daemon still
    # holding the pre-change module keeps writing old-shape rows until it restarts,
    # and every reader downstream would render those absent facts as "None".
    return compute_for_day(conn, date_str) if _is_stale(payload) else payload


def get_range(conn: sqlite3.Connection, days: int = 7) -> list[dict]:
    """Same staleness contract as get_day — weekly_summary, the cloud feed and
    my_stats all read through here, so skipping the check would let exactly the
    rows that mix two deep-work meanings back into the trend."""
    rows = conn.execute(
        "SELECT date, payload FROM daily_stats ORDER BY date DESC LIMIT ?",
        (days,)).fetchall()
    out = []
    for r in rows:
        payload = json.loads(r["payload"])
        # Bounded: once healed, rows stay fresh and this is a no-op. Only a daemon
        # holding the pre-change module can re-stale one, and then only today's.
        out.append(compute_for_day(conn, r["date"]) if _is_stale(payload) else payload)
    return out


def recompute_stale(conn: sqlite3.Connection, limit: int = 400) -> int:
    """Recompute rows written before deep work was measured over work stretches — a
    one-time cleanup after the metric changed. Rows missing `deepwork_sessions` hold
    the OLD per-category semantics, whose deepwork_minutes is much smaller for the
    same day; leaving them mixes two meanings in one trend. Returns count updated."""
    stale = [r["date"] for r in conn.execute(
        "SELECT date, payload FROM daily_stats ORDER BY date DESC LIMIT ?", (limit,))
        if "deepwork_sessions" not in json.loads(r["payload"] or "{}")]
    for date_str in stale:
        compute_for_day(conn, date_str)
    return len(stale)
