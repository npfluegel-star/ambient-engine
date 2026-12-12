"""Nightly batch precompute (Phase 3, Workstream B).

Run by `ambient precompute` from a 3am AC-power-gated LaunchAgent. Because nobody is
waiting at 3am, we can afford the BIG model's slow cold-load to produce Claude-adjacent
quality (a real morning-briefing narrative) and cache it in `meta` for the day. The
live scans (e.g. triggers.scan_briefing) read the cache and fall back to the cheap path
if it's absent — so daytime RAM is never spent on the big model.

Read-only toward the outside world; proposes, never acts.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timedelta

from ambient.engine import daily_stats
from ambient.llm import ollama_client
from ambient.store import queries as q

_KEY = "precompute:{date}"


def _store(conn: sqlite3.Connection, date: str, data: dict) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_KEY.format(date=date), json.dumps(data)))
    conn.commit()


def get_for(conn: sqlite3.Connection, date: str) -> dict:
    """The big-model artifacts precomputed for `date` (YYYY-MM-DD), or {} if none."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?",
                       (_KEY.format(date=date),)).fetchone()
    if not row:
        return {}
    try:
        return json.loads(row["value"]) or {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _briefing_narrative(conn: sqlite3.Connection, now: datetime, date: str) -> str | None:
    """A big-model narrative for the day: yesterday's recap + today's plan. Inputs are
    all known at 3am (yesterday's stats + today's calendar)."""
    local = now.astimezone(q.PACIFIC)
    yesterday = daily_stats.get_day(
        conn, (local.date() - timedelta(days=1)).isoformat())
    meetings = [m["title"] for m in conn.execute(
        'SELECT title FROM enrichments WHERE kind="calendar_event" '
        'AND start LIKE ? ORDER BY start', (date + "%",)).fetchall() if m["title"]]
    # Defaults are load-bearing, not defensive habit: this prompt tells the model to
    # "report the measured numbers", so a bare .get() miss would have it narrate the
    # literal string "None" to the user as fact. Omit what wasn't measured instead.
    longest_cat = yesterday.get("longest_block_category")
    deep = yesterday.get("deepwork_minutes", 0)
    sessions = yesterday.get("deepwork_sessions")
    longest = yesterday.get("longest_block_minutes")
    thrash = yesterday.get("thrash_count")
    facts = f"{deep} min of deep work"
    if sessions is not None:
        facts += f" across {sessions} unbroken session(s)"
    if longest is not None:
        facts += (f", longest {longest} min"
                  + (f" on {longest_cat}" if longest_cat else ""))
    if thrash is not None:
        facts += f", broke from work to non-work {thrash} time(s)"
    prompt = (
        "Write a crisp morning briefing for a VC (2-4 sentences, no preamble). "
        f"Yesterday: {facts}, "
        f"time by category {yesterday.get('time_by_category', {})}. "
        f"Today's meetings: {', '.join(meetings) or 'none'}. "
        "Recap yesterday briefly, then frame today and what to prioritize. "
        "Report the measured numbers; do not invent a focus score or rating.")
    return ollama_client.reason(prompt, tier="big", num_predict=300)


def _weekly_narrative(conn: sqlite3.Connection) -> str | None:
    """A big-model honest weekly review from the last 7 days' stats. Only worth running
    Monday night (when scan_weekly_review consumes it) — gated by the caller."""
    from ambient.engine import weekly

    s = weekly.weekly_summary(conn, days=7)
    if not s:
        return None
    gaps = s.get("priority_gaps")
    prompt = (
        "Write an honest weekly review for a VC (2-4 sentences, no preamble), then 2-3 "
        "concrete changes for next week. "
        f"Active {s.get('active_hours')}h, deep-work {s.get('deepwork_hours')}h "
        f"({s.get('avg_deepwork_minutes')} min on a typical working day, best "
        f"unbroken stretch {s.get('longest_block_minutes')} min), "
        f"meetings {s.get('meeting_hours')}h, broke from work to non-work "
        f"{s.get('thrash_count')} time(s) all week. "
        f"Time by category: {s.get('time_by_category_pct')}. "
        + (f"Stated-vs-actual gaps (most underspent first): {gaps}. " if gaps else "")
        + "Be direct about where the week drifted from what matters. "
        "Report the measured numbers; do not invent a focus score or rating.")
    return ollama_client.reason(prompt, tier="big", num_predict=320)


def precompute_day(conn: sqlite3.Connection, now: datetime | None = None) -> dict:
    """Generate + cache the day's big-model artifacts. Returns what was cached."""
    from ambient.store import distill

    now = now or q.utc_now()
    local = now.astimezone(q.PACIFIC)
    date = local.date().isoformat()
    data: dict = {}

    narrative = _briefing_narrative(conn, now, date)
    if narrative and narrative.strip():
        data["briefing_narrative"] = narrative.strip()
        # The big model's output is a teacher target — distill it into the small twin.
        # Date-stamp the task so each night accrues a distinct pair (not dropped by the
        # UNIQUE(task, source) constraint).
        distill.record(conn, f"morning briefing narrative {date}",
                       narrative.strip(), "big_model")

    # Weekly review is only consumed Monday morning — generate it Monday night only.
    if local.weekday() == 0:
        weekly_text = _weekly_narrative(conn)
        if weekly_text and weekly_text.strip():
            data["weekly_narrative"] = weekly_text.strip()
            distill.record(conn, f"weekly review narrative {date}",
                           weekly_text.strip(), "big_model")

    # Store the shipped artifacts (the morning-briefing cache the live path depends on) FIRST — so the R&D
    # reflection below can never delay or fail that write.
    _store(conn, date, data)

    # GEPA reflection: nightly (AC power), let the model propose a sharper verifier rubric from any NEW certified
    # judgments — gated by the held-out eval + human ratification (can only QUEUE a proposal). Fail-open, and run
    # AFTER the cache write so a slow/degraded embedder can't hold up the briefing.
    try:
        from ambient.engine import gepa
        gepa.reflect(conn)
    except Exception as exc:  # noqa: BLE001
        print(f"gepa reflect failed: {exc}", file=sys.stderr)

    return data
