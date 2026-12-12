"""Activity sessions — the behavioral unit: a contiguous run of events in one
app/entity, with an LLM-derived ACTION label ("reviewing a PR"). Together with
the start time this is the "I do XX in YY at ZZ" model.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone

from ambient.engine import categories, lowsignal
from ambient.llm import ollama_client
from ambient.store import queries as q

GAP_MINUTES = 3            # a >3 min gap (or app change) ends a session
MAX_LABEL_TRIES = 3
SAMPLE_CAP = 600

_LABEL_PROMPT = (
    "A user spent {mins} minutes in {app}. On screen / typed: {samples}\n\n"
    "In 3-7 words, what task were they doing? Reply with ONLY the activity "
    "phrase (e.g. 'reviewing a pull request', 'drafting investor outreach', "
    "'browsing deal pipeline'). Activity:"
)


def _local(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(q.PACIFIC)


def _sample_text(group: list[sqlite3.Row]) -> str:
    seen: list[str] = []
    for r in group:
        # Terminal scrollback is noise for action-labeling; keep only its title.
        pieces = [r["window_title"]]
        if not lowsignal.is_low_signal_ocr(r["app"], r["type"]):
            pieces.append(r["text"])
        for piece in pieces:
            if piece and piece not in seen:
                seen.append(piece)
    return " · ".join(seen)[:SAMPLE_CAP]


def build_sessions(conn: sqlite3.Connection, gap_minutes: int = GAP_MINUTES,
                   max_events: int = 2000) -> int:
    """Group un-sessioned, settled events into sessions. Returns count created."""
    cutoff = q.iso_z(q.utc_now() - timedelta(minutes=gap_minutes))
    rows = conn.execute(
        "SELECT rowid_alias, ts, app, type, app_name, entity_id, window_title, "
        "text, dwell_seconds FROM events "
        "WHERE session_id IS NULL AND ts < ? AND type IN "
        "('focus_switch','keystroke','screen_ocr','active_tick') ORDER BY ts LIMIT ?",
        (cutoff, max_events),
    ).fetchall()
    if not rows:
        return 0

    created = 0
    group: list[sqlite3.Row] = []

    def flush(g: list[sqlite3.Row]) -> None:
        nonlocal created
        if not g:
            return
        start, end = g[0]["ts"], g[-1]["ts"]
        ents = [r["entity_id"] for r in g if r["entity_id"] is not None]
        entity_id = Counter(ents).most_common(1)[0][0] if ents else None
        lt = _local(start)
        cur = conn.execute(
            "INSERT INTO sessions (start_ts, end_ts, app, app_name, entity_id, "
            "event_count, dwell_seconds, sample_text, weekday, hour, category) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (start, end, g[0]["app"], g[0]["app_name"], entity_id, len(g),
             sum(r["dwell_seconds"] or 0 for r in g), _sample_text(g),
             lt.weekday(), lt.hour, categories.categorize(None, g[0]["app_name"])),
        )
        sid = cur.lastrowid
        conn.executemany(
            "UPDATE events SET session_id = ? WHERE rowid_alias = ?",
            [(sid, r["rowid_alias"]) for r in g],
        )
        created += 1

    prev = None
    for r in rows:
        if group and (r["app"] != group[-1]["app"]
                      or (_local(r["ts"]) - _local(prev["ts"]))
                      > timedelta(minutes=gap_minutes)):
            flush(group)
            group = []
        group.append(r)
        prev = r
    flush(group)
    return created


def label_sessions(conn: sqlite3.Connection, use_llm: bool = True,
                   budget: int = 6) -> int:
    """Assign an action label to unlabeled sessions (bounded LLM, retried)."""
    if not use_llm:
        return 0
    rows = conn.execute(
        "SELECT id, app_name, sample_text, start_ts, end_ts FROM sessions "
        "WHERE action IS NULL AND labeled < ? ORDER BY id DESC LIMIT ?",
        (MAX_LABEL_TRIES, budget),
    ).fetchall()
    labeled = 0
    for r in rows:
        conn.execute("UPDATE sessions SET labeled = labeled + 1 WHERE id = ?",
                     (r["id"],))
        if not r["sample_text"]:
            continue
        mins = max(1, int((_local(r["end_ts"]) - _local(r["start_ts"])).total_seconds() / 60))
        prompt = _LABEL_PROMPT.format(mins=mins, app=r["app_name"] or "an app",
                                      samples=r["sample_text"])
        out = ollama_client.generate(prompt, num_predict=24)
        if out:
            action = out.splitlines()[0].strip().strip('".').lower()
            if action and len(action) <= 80:
                conn.execute(
                    "UPDATE sessions SET action = ?, category = ? WHERE id = ?",
                    (action, categories.categorize(action, r["app_name"]), r["id"]))
                labeled += 1
    return labeled


def backfill_categories(conn: sqlite3.Connection, limit: int = 5000) -> int:
    """Set `category` on sessions missing it (after migration). Returns count."""
    rows = conn.execute(
        "SELECT id, action, app_name FROM sessions WHERE category IS NULL LIMIT ?",
        (limit,)).fetchall()
    for r in rows:
        conn.execute("UPDATE sessions SET category = ? WHERE id = ?",
                     (categories.categorize(r["action"], r["app_name"]), r["id"]))
    return len(rows)


def recategorize_all(conn: sqlite3.Connection) -> int:
    """Re-derive `category` for every labeled session from its current action — a
    one-time cleanup after the category rules evolve. Returns count updated."""
    rows = conn.execute(
        "SELECT id, action, app_name FROM sessions WHERE action IS NOT NULL"
    ).fetchall()
    for r in rows:
        conn.execute("UPDATE sessions SET category = ? WHERE id = ?",
                     (categories.categorize(r["action"], r["app_name"]), r["id"]))
    return len(rows)
