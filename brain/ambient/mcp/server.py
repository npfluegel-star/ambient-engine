"""Ambient local MCP server — the catcher's read-only window into Claude.

Exposes the context engine as MCP tools so any interactive Claude session can
pull pre-assembled context. All tools are read-only. Entity resolution and
semantic (vector) hits are enriched in M4; calendar correlation in M3 — until
then those fields are present but empty, so the surface is stable.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from mcp.server.fastmcp import FastMCP

from ambient.engine import embed
from ambient.llm import ollama_client
from ambient.store import db, entities, queries as q

mcp = FastMCP("ambient")


def _conn() -> sqlite3.Connection:
    # Short-lived connection per call; FastMCP may dispatch tools across threads.
    return db.connect()


def _audit(conn: sqlite3.Connection, tool: str, summary: str = "") -> None:
    """Record an MCP access — the egress ledger (what Claude pulled, when)."""
    try:
        conn.execute("INSERT INTO mcp_audit(tool, summary) VALUES (?, ?)",
                     (tool, summary[:200]))
    except sqlite3.OperationalError:
        pass


def _entity_name(conn: sqlite3.Connection, entity_id) -> str | None:
    return entities.canonical_for(conn, entity_id) if entity_id else None


def _summarize(entity, activity, meetings, lookback_days) -> str:
    """One-paragraph brief — LLM-written if Ollama is up, else templated."""
    fallback = (
        f"{len(activity)} recent activity hit(s) and {len(meetings)} related "
        f"meeting(s) for '{entity}' in the last {lookback_days} days."
    )
    if not ollama_client.available():
        return fallback
    titles = ollama_client.fit(
        "; ".join(a["window_title"] for a in activity[:6] if a["window_title"]), 1500)
    mtg = ollama_client.fit(
        "; ".join(m["title"] for m in meetings[:4] if m.get("title")), 600)
    prompt = (
        f"Write a 1-2 sentence context brief for '{entity}' for a VC. "
        f"Recent activity: {titles or 'none'}. Meetings: {mtg or 'none'}. "
        f"Be concrete and terse; no preamble."
    )
    return ollama_client.generate(prompt, num_predict=120) or fallback


def _seconds_since(ts_iso: str) -> int:
    from datetime import datetime, timezone

    try:
        t = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
        return max(0, int((q.utc_now() - t.astimezone(timezone.utc)).total_seconds()))
    except ValueError:
        return 0


def _segment(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    return {
        "ts": row["ts"],
        "app": row["app_name"] or row["app"],
        "window_title": row["window_title"],
        "entity": _entity_name(conn, row["entity_id"]),
        "dwell_seconds": row["dwell_seconds"],
        "type": row["type"],
    }


@mcp.tool()
def current_focus() -> dict[str, Any]:
    """What the user is doing right now: frontmost app, window title, dwell, idle."""
    conn = _conn()
    try:
        _audit(conn, "current_focus")
        row = q.latest_event(conn)
        if row is None:
            return {"app": None, "window_title": None, "entity": None,
                    "since": None, "dwell_seconds": 0, "is_idle": False}
        return {
            "app": row["app_name"] or row["app"],
            "window_title": row["window_title"],
            "entity": _entity_name(conn, row["entity_id"]),
            "since": row["ts"],
            "dwell_seconds": _seconds_since(row["ts"]),
            "is_idle": bool(row["is_idle"]) or row["type"] == "idle",
        }
    finally:
        conn.close()


@mcp.tool()
def whats_open() -> dict[str, Any]:
    """Apps active in the last 2 hours with ACTIVE minutes (engaged time, idle
    excluded — not raw foreground dwell) and when each was last used."""
    from ambient.engine import daily_stats

    conn = _conn()
    try:
        _audit(conn, "whats_open")
        since = q.ago(120)
        mins = {a["app"]: a["active_minutes"]
                for a in daily_stats.app_active_minutes(conn, since)}
        return {
            "apps": [
                {"app": (r["app_name"] or r["app"]),
                 "active_minutes": mins.get(r["app_name"] or r["app"], 0),
                 "last_active": r["last_active"]}
                for r in q.distinct_active_apps(conn, since)
            ],
            "active_entities": q.active_entities(conn, since),
        }
    finally:
        conn.close()


@mcp.tool()
def recall_recent_activity(window_minutes: int = 60, limit: int = 200) -> dict[str, Any]:
    """What you did over the window, correlated with meetings. `timeline` is a
    coarse, labeled, chronological view of activity sessions that covers the WHOLE
    window (use a large `window_minutes` for a full day / "what did I do today");
    `recent_segments` is the fine-grained raw tail (last `limit` events) for detail.
    (`activity_timeline` gives the same day view plus time-by-app, if available.)"""
    conn = _conn()
    try:
        _audit(conn, "recall_recent_activity", f"window_minutes={window_minutes}")
        since = q.ago(window_minutes)
        timeline = [
            {"time": s["start_ts"], "app": s["app_name"], "action": s["action"],
             "entity": _entity_name(conn, s["entity_id"]),
             "minutes": round((s["dwell_seconds"] or 0) / 60, 1)}
            for s in q.sessions_in_window(conn, since, min_dwell=60)
        ]
        segs = [_segment(conn, r) for r in q.events_in_window(conn, since, limit)]
        meetings = [
            {"title": m["title"], "start": m["start"], "end": m["end"],
             "source": m["source"], "attendees": json.loads(m["attendees"] or "[]")}
            for m in q.enrichments_in_window(conn, since, q.iso_z(q.utc_now()))
        ]
        return {"window_since": since, "timeline": timeline,
                "recent_segments": segs, "meetings_in_window": meetings}
    finally:
        conn.close()


@mcp.tool()
def activity_timeline(hours: int = 24, min_minutes: int = 1) -> dict[str, Any]:
    """A whole-day (or last-N-hours) summary of what you actually did: a
    CHRONOLOGICAL timeline of labeled activity sessions, time-by-app totals, and
    meetings in range. Use this for "what have I been up to today / this morning /
    this week". `min_minutes` drops sessions shorter than that to keep it readable
    (pass 0 for everything)."""
    conn = _conn()
    try:
        _audit(conn, "activity_timeline", f"hours={hours} min_minutes={min_minutes}")
        since = q.ago(hours * 60)
        sess = q.sessions_in_window(conn, since, min_dwell=min_minutes * 60)
        timeline = [
            {"time": s["start_ts"], "app": s["app_name"], "action": s["action"],
             "entity": _entity_name(conn, s["entity_id"]),
             "minutes": round((s["dwell_seconds"] or 0) / 60, 1)}
            for s in sess
        ]
        by_app = [
            {"app": r["app_name"], "active_minutes": round(r["minutes"] or 0),
             "sessions": r["sessions"]}
            for r in q.app_time_in_window(conn, since)
        ]
        meetings = [
            {"title": m["title"], "start": m["start"], "end": m["end"],
             "source": m["source"], "attendees": json.loads(m["attendees"] or "[]")}
            for m in q.enrichments_in_window(conn, since, q.iso_z(q.utc_now()))
        ]
        return {"since": since, "session_count": len(timeline),
                "truncated": len(sess) >= 400, "timeline": timeline,
                "by_app": by_app[:20], "meetings": meetings}
    finally:
        conn.close()


@mcp.tool()
def my_stats(date: str | None = None, days: int = 1) -> dict[str, Any]:
    """Your work scorecard ("Whoop for work"), reported as measured facts:
    deepwork_minutes + deepwork_sessions (unbroken stretches of work >= 15 min),
    longest_block_minutes/_category, thrash_count (times work broke for non-work),
    time-by-category, top entities, meetings. Moving between work categories
    (building/dealflow/research) is work staying work — it does NOT break a stretch.
    Pass `date` (YYYY-MM-DD local) for one day, or `days` for the last N days. Use
    for "how was my day/week, am I over-indexed on email, how's my deep work
    trending." NOTE: `focus_score` is DEPRECATED and retained only for the historical
    trend — it is a ratio that fell as real output rose. Do not report it."""
    from ambient.engine import daily_stats

    conn = _conn()
    try:
        _audit(conn, "my_stats", f"date={date} days={days}")
        if date or days <= 1:
            return {"day": daily_stats.get_day(conn, date)}
        return {"days": daily_stats.get_range(conn, days)}
    finally:
        conn.close()


@mcp.tool()
def context_for(entity: str, lookback_days: int = 14) -> dict[str, Any]:
    """Everything known about an entity (company/person/doc): activity, meetings, hits."""
    conn = _conn()
    try:
        _audit(conn, "context_for", entity)
        since = q.ago(lookback_days * 24 * 60)
        # Prefer resolved-entity activity; fall back to keyword hits.
        entity_id = entities.find_by_text(conn, entity)
        if entity_id is not None:
            rows = q.events_for_entity(conn, entity_id, since, limit=20)
        else:
            rows = q.fts_search(conn, entity, limit=20, since_iso=since)
        activity = [
            {"when": h["ts"], "app": h["app_name"] or h["app"],
             "window_title": h["window_title"], "dwell_seconds": h["dwell_seconds"]}
            for h in rows
        ]
        meetings = [
            {"title": m["title"], "start": m["start"], "end": m["end"],
             "attendees": json.loads(m["attendees"] or "[]")}
            for m in q.enrichments_for_entity(conn, entity, since)
        ]
        semantic = embed.semantic_search(conn, entity, k=8)
        summary = _summarize(entity, activity, meetings, lookback_days)
        return {
            "entity": entity,
            "aliases": [],
            "recent_activity": activity,
            "related_meetings": meetings,
            "semantic_hits": semantic,
            "summary": summary,
        }
    finally:
        conn.close()


@mcp.tool()
def search_history(query: str, limit: int = 20, since: str | None = None) -> dict[str, Any]:
    """Keyword search over everything captured (app names + window titles)."""
    conn = _conn()
    try:
        _audit(conn, "search_history", query)
        rows = q.fts_search(conn, query, limit=limit, since_iso=since)
        return {
            "hits": [
                {"when": r["ts"], "app": r["app_name"] or r["app"],
                 "window_title": r["window_title"],
                 "entity": _entity_name(conn, r["entity_id"]),
                 "snippet": r["snippet"]}
                for r in rows
            ]
        }
    finally:
        conn.close()


@mcp.tool()
def what_i_usually_do(app: str | None = None, weekday: int | None = None,
                      hour: int | None = None) -> dict[str, Any]:
    """Your behavioral patterns — what you typically do, in which app, at which
    time ("I do XX in YY at ZZ"). Optionally filter by app (name substring),
    weekday (0=Mon..6=Sun), or hour (0-23)."""
    from ambient.engine import behavior

    conn = _conn()
    try:
        _audit(conn, "what_i_usually_do", f"app={app} wd={weekday} h={hour}")
        return behavior.usual_behavior(conn, app=app, weekday=weekday, hour=hour)
    finally:
        conn.close()


@mcp.tool()
def code_projects(limit: int = 12) -> dict[str, Any]:
    """What you're building in Claude Code: per-project rollup (sessions, prompts,
    commands, file edits, last active), most-recently-active first. Your build map."""
    from ambient.engine import code

    conn = _conn()
    try:
        _audit(conn, "code_projects", f"limit={limit}")
        return {"projects": code.projects(conn, limit)}
    finally:
        conn.close()


@mcp.tool()
def resume_project(project: str) -> dict[str, Any]:
    """Where you left off in a project's last Claude Code session — branch, last
    active time, counts, and your most recent prompts. Use it to pick a tool back up."""
    from ambient.engine import code

    conn = _conn()
    try:
        _audit(conn, "resume_project", project)
        r = code.resume(conn, project)
        return r or {"error": f"no Claude Code sessions for {project!r}"}
    finally:
        conn.close()


@mcp.tool()
def my_prompts(query: str, limit: int = 20) -> dict[str, Any]:
    """Search your own Claude Code prompt library (all projects) by keyword — your
    accumulated way of directing Claude. Returns matching prompts, most recent first."""
    from ambient.engine import code

    conn = _conn()
    try:
        _audit(conn, "my_prompts", query)
        return {"matches": code.search_prompts(conn, query, limit)}
    finally:
        conn.close()


@mcp.tool()
def what_works() -> dict[str, Any]:
    """Which of YOUR Claude Code prompt habits actually land clean results —
    phrasing features ranked by how much they lift your effectiveness (edits landed,
    no retries), with examples. Knowledge about how you best drive Claude."""
    from ambient.engine import prompts

    conn = _conn()
    try:
        _audit(conn, "what_works")
        return prompts.what_works(conn)
    finally:
        conn.close()


@mcp.tool()
def best_prompts(query: str | None = None, limit: int = 15) -> dict[str, Any]:
    """Your highest-outcome prompts (landed edits, never corrected) — a curated
    library of what worked, optionally filtered by keyword."""
    from ambient.engine import prompts

    conn = _conn()
    try:
        _audit(conn, "best_prompts", query or "")
        return {"prompts": prompts.best_prompts(conn, query, limit)}
    finally:
        conn.close()


@mcp.tool()
def improve_prompt(draft: str) -> dict[str, Any]:
    """Suggest a sharper version of a draft Claude Code prompt, using the habits that
    work best for you (from what_works). SUGGESTION ONLY — it never sends or runs."""
    from ambient.engine import prompts

    conn = _conn()
    try:
        _audit(conn, "improve_prompt", draft[:60])
        return prompts.improve(conn, draft)
    finally:
        conn.close()


@mcp.tool()
def find_prior_work(query: str, exclude_project: str | None = None,
                    limit: int = 8) -> dict[str, Any]:
    """Recall how you tackled something similar in OTHER repos — your effective
    prompts matching `query` across all projects (cross-project engineering memory).
    Use when starting work that resembles past builds."""
    from ambient.engine import code

    conn = _conn()
    try:
        _audit(conn, "find_prior_work", query)
        return {"matches": code.find_prior_work(conn, query, exclude_project, limit)}
    finally:
        conn.close()


@mcp.tool()
def recall(query: str, limit: int = 6) -> dict[str, Any]:
    """Pull the user's most relevant REAL reference points for a query — from his voice
    corpus (git commits, shell, docs, sent messages, browser) + his effective prompts.
    Use to ground a request in how he's actually worked, decided, and written before."""
    from ambient.engine import retrieval

    conn = _conn()
    try:
        _audit(conn, "recall", query)
        return {"refs": retrieval.retrieve(conn, query, limit)}
    finally:
        conn.close()


@mcp.tool()
def twin_context(task: str, query: str | None = None) -> dict[str, Any]:
    """Be the user's twin for `task`. Returns ONE grounding bundle so you can write or
    decide in his voice: real reference points from his voice corpus (`voice_refs`),
    the phrasings that work for him (`prompting_tips` / `exemplar_prompts` /
    `best_prompts`), and what he's doing right now (`current_focus`). `query`
    (defaults to `task`) tunes the recall. Use BEFORE drafting in his voice; the
    twin proposes — the user still approves every real action."""
    from ambient.engine import twin

    conn = _conn()
    try:
        _audit(conn, "twin_context", task[:60])
        return twin.compose_persona(conn, task, query)
    finally:
        conn.close()


@mcp.tool()
def grade_catch(catch_id: str, verdict: str, note: str | None = None) -> dict[str, Any]:
    """Grade a proactive brief/catch 👍/👎 so Ambient learns what's useful and
    tunes itself. `verdict`: 'good'/'useful'/'up' or 'bad'/'noise'/'down'. On a 👎,
    pass `note` with WHY it wasn't useful (great training signal)."""
    from ambient.store import catches

    conn = _conn()
    try:
        v = (verdict or "").strip().lower()
        good = v in ("good", "useful", "up", "yes", "helpful", "👍", "thumbs up")
        status = "acted" if good else "dismissed"
        _audit(conn, "grade_catch", f"{catch_id}={status}")
        ok = catches.grade(conn, catch_id, status, note)
        return {"catch_id": catch_id, "graded": status, "note": note,
                "applied": bool(ok)}
    finally:
        conn.close()


@mcp.tool()
def list_catches(status: str = "new", limit: int = 20) -> dict[str, Any]:
    """The queue of Ambient's open proposals (the "twin inbox") — catches the user hasn't
    acted on yet, ranked by relevance. Each has a `suggested_prompt` (the proposed
    work) + `catch_id`. Use to DRAIN the queue: for each, get_catch + twin_context,
    draft in his voice, get approval, then grade_catch. `status`: 'new' (default)."""
    from ambient.store import catches

    conn = _conn()
    try:
        _audit(conn, "list_catches", status)
        return {"catches": catches.list_open(conn, status, limit)}
    finally:
        conn.close()


# --- driving-style capture (the `drive/` spine) ------------------------------------
# A parallel queue to catches: durable operating heuristics (kind=style) + reusable
# procedures (kind=procedure) mined from how the user actually works. Detection is model-free;
# The user is the sole grader; grade_style is the ONLY path to status='accepted'.

@mcp.tool()
def propose_styles(min_lines: int = 20, spread: bool = False) -> dict[str, Any]:
    """Mine grounded driving-style candidates from how the user actually works — his real Claude
    Code sessions + measured prompt/behavior signals — and enqueue them for review. Detection
    is DETERMINISTIC and MODEL-FREE; nothing is promoted here. Candidates land as 'proposed'
    for /style-review. Returns how many new candidates were enqueued.
    `spread=True` relaxes the per-source quality floors so the WITHIN-source gradient surfaces
    (both likely-accepts AND likely-rejects in one source) — use it with style_batch to grade a
    de-confounding batch that breaks the (kind,source) genre confound keeping the taste model dormant."""
    from ambient.drive import mine

    conn = _conn()
    try:
        _audit(conn, "propose_styles", f"min_lines={min_lines} spread={spread}")
        ids = mine.propose(conn, min_lines=min_lines, spread=spread)
        return {"enqueued": len(ids), "style_ids": ids, "spread": spread}
    finally:
        conn.close()


@mcp.tool()
def style_batch(source: str, n: int = 12) -> dict[str, Any]:
    """A same-source DE-CONFOUNDING review batch: the strongest (likely-accept) AND weakest
    (likely-reject) ungraded candidates from ONE `source` ('detector' | 'what_works'), so grading
    the batch produces BOTH labels WITHIN one source. This is the fix for the genre confound that
    keeps the taste/endorsement model dormant (a source that is all-accepts or all-rejects is
    predictable from its bucket alone, so a dumb baseline out-ranks the model). WORKFLOW: run
    propose_styles(spread=True) first (surfaces the weak end), then style_batch('detector') and
    style_batch('what_works'), present the strong+weak candidates together, and grade each with
    grade_style — aim for a shape like ~5 detector-rejects + ~5 what_works-accepts + ~5
    what_works-rejects. Grading writes through grade_style (the user stays the sole grader)."""
    from ambient.store import styles

    conn = _conn()
    try:
        _audit(conn, "style_batch", f"{source} n={n}")
        return {"source": source, "batch": styles.balanced_batch(conn, source, n)}
    finally:
        conn.close()


@mcp.tool()
def list_styles(status: str = "proposed", limit: int = 30) -> dict[str, Any]:
    """The driving-style review queue — candidate operating principles (kind=style) and
    procedures (kind=procedure) mined from how the user drives, ranked by the RAW measured axes
    (consistency, frequency, effectiveness — never a composite score). DRAIN via /style-review:
    for each, get_style for the full evidence, phrase the artifact, get the user's explicit
    approval, then grade_style. `status`: 'proposed' (default) | 'accepted' | 'rejected'."""
    from ambient.drive import rank
    from ambient.store import styles

    conn = _conn()
    try:
        _audit(conn, "list_styles", status)
        rows = styles.list_by_status(conn, status, limit)
        rows = rank.rank(conn, rows)  # reward-ranked (contested-first) if promoted; else raw-axes
        return {"styles": [styles.compact(d) for d in rows]}
    finally:
        conn.close()


@mcp.tool()
def get_style(style_id: str) -> dict[str, Any]:
    """Full evidence bundle for one style candidate — the measured metrics, sample session
    instances, and provenance session ids that GROUND it. Pull this before grading so the user
    judges against directly-measured data, not a claim."""
    from ambient.store import styles

    conn = _conn()
    try:
        _audit(conn, "get_style", style_id)
        s = styles.get(conn, style_id)
        return s or {"error": f"no style candidate {style_id!r}"}
    finally:
        conn.close()


@mcp.tool()
def my_styles(limit: int = 50) -> dict[str, Any]:
    """How the user drives — his ACCEPTED operating principles (kind=style) and procedures
    (kind=procedure), the ones he graded 'keep', each with the measured evidence that grounds
    it. Load this to make a session work like him: apply the style principles as always-on
    operating defaults, in his voice. (These mirror the promoted feedback-*.md memory
    principles; call this for the crisp, evidence-backed list.)"""
    from ambient.store import styles

    conn = _conn()
    try:
        _audit(conn, "my_styles", f"limit={limit}")
        items = [
            {"principle": s.get("principle"), "kind": s["kind"],
             "consistency": s.get("consistency"), "frequency": s.get("frequency"),
             "effectiveness": s.get("effectiveness"),
             "evidence": (s.get("evidence") or {}).get("note")}
            for s in styles.accepted(conn, limit)
        ]
        return {"driving_styles": items, "n": len(items)}
    finally:
        conn.close()


@mcp.tool()
def style_preamble() -> dict[str, Any]:
    """The user's accepted driving styles as an injectable "drive like the user" system-prompt block —
    a portable operating-profile usable by any agent. Paste it in to make a session apply his
    operating defaults."""
    from ambient.engine import twin

    conn = _conn()
    try:
        _audit(conn, "style_preamble", "")
        return {"preamble": twin.style_preamble(conn)}
    finally:
        conn.close()


@mcp.tool()
def style_gaps() -> dict[str, Any]:
    """Coaching targets — for each driving style the user ENDORSED (accepted), his ACTUAL recent
    consistency and the gap (1 - consistency). Biggest-gap first: the styles he believes in but
    doesn't yet do reliably. Pairs with The Corner (which detects the misses in the moment)."""
    from ambient.drive import gap

    conn = _conn()
    try:
        _audit(conn, "style_gaps", "")
        return {"gaps": gap.style_gaps(conn)}
    finally:
        conn.close()


@mcp.tool()
def style_trends() -> dict[str, Any]:
    """Self-mirror — for each endorsed driving style, weekly consistency over time and whether
    it's rising / steady / falling. Is the user internalizing his techniques (the Corner's north star)?"""
    from ambient.drive import trends

    conn = _conn()
    try:
        _audit(conn, "style_trends", "")
        return {"trends": trends.style_trends(conn)}
    finally:
        conn.close()


@mcp.tool()
def style_conformance(source: str, consistency: float | None = None,
                      kind: str = "style", rung: int = 3) -> dict[str, Any]:
    """"Is this how the user works?" — score a candidate move's grounded features with the style
    reward model. Only available once the model has EARNED promotion (beats the transparent
    per-source rule); otherwise reports unavailable rather than a made-up number."""
    from ambient.drive import reward

    conn = _conn()
    try:
        _audit(conn, "style_conformance", source)
        if not reward.is_promoted(conn):
            return {"available": False,
                    "reason": "reward model dormant (hasn't beaten the transparent baseline yet)"}
        p = reward.predict(conn, {"source": source, "consistency": consistency,
                                  "kind": kind, "rung": rung})
        return {"available": True, "conformance": p}
    finally:
        conn.close()


@mcp.tool()
def grade_style(style_id: str, verdict: str, note: str | None = None) -> dict[str, Any]:
    """The user's ORACLE grade on a driving-style candidate. `verdict`: 'accept' | 'reject'. This
    is the ONLY path to status='accepted' — nothing is ever promoted autonomously. On a reject,
    pass `note` with WHY (the strong signal for the gold set that trains what counts as real
    style). NOTE: accepting records the verdict but does NOT itself write a home file —
    /style-review routes an accepted candidate through its audited writer (promote_principle.py
    for style, promote_skill.py for procedure) only after your explicit per-candidate approval."""
    from ambient.store import styles

    conn = _conn()
    try:
        v = (verdict or "").strip().lower()
        if v in ("accept", "yes", "up", "good", "approve", "👍"):
            v = "accept"
        elif v in ("reject", "no", "down", "bad", "dismiss", "👎"):
            v = "reject"
        else:
            return {"error": f"verdict must be accept|reject, got {verdict!r}", "applied": False}
        _audit(conn, "grade_style", f"{style_id}={v}")
        ok = styles.grade(conn, style_id, v, note)
        conn.commit()
        return {"style_id": style_id, "graded": v, "note": note, "applied": bool(ok)}
    finally:
        conn.close()


# --- judgment capture (the `judgment/` spine) --------------------------------------
# Capture the user's judgment at DECISION POINTS as it happens. Capture-only — nothing acts on it.

@mcp.tool()
def record_judgment(kind: str, steer: str, context: str | None = None,
                    change: str | None = None, tags: list[str] | None = None,
                    session_id: str | None = None) -> dict[str, Any]:
    """Log a JUDGMENT MOMENT the instant the user steers you — a point where his input changed this
    session's trajectory in a way your default wouldn't have. Call it AS IT HAPPENS:
      - kind='correction' (he redirects you) | 'taste' (he calls something slop / off aesthetically)
        | 'structure' (he changes how the work is framed/decomposed) | 'rebuild' (he scraps a
        local-optimum structure to go far further — the '3 steps back = 10 forward' move).
    `steer` = what he said (the signal, required); `context` = what you were doing/proposing (the
    before); `change` = what changed as a result (the after). This builds his reviewable "how the user
    thinks" corpus. High-trust (in_moment). Local-only write; capture-only — nothing acts on it yet."""
    from ambient.store import judgments

    k = (kind or "").strip().lower()
    if k not in judgments.KINDS:
        return {"recorded": False, "error": f"kind must be one of {judgments.KINDS}"}
    if not (steer or "").strip():
        return {"recorded": False, "error": "steer (what the user said) is required"}
    conn = _conn()
    try:
        _audit(conn, "record_judgment", k)
        rid = judgments.insert(conn, {"kind": k, "steer": steer, "context": context,
                                      "change": change, "tags": tags, "session_id": session_id,
                                      "provenance": "in_moment"})
        conn.commit()
        return {"recorded": bool(rid), "kind": k}
    finally:
        conn.close()


@mcp.tool()
def list_judgments(kind: str | None = None, limit: int = 30) -> dict[str, Any]:
    """The user's captured judgment moments (corrections, taste calls, structure choices, rebuilds) —
    his reviewable 'how I think' corpus. Optionally filter by `kind`. Most recent first."""
    from ambient.store import judgments

    conn = _conn()
    try:
        _audit(conn, "list_judgments", kind or "all")
        return {"judgments": judgments.list(conn, kind, limit)}
    finally:
        conn.close()


@mcp.tool()
def my_judgments() -> dict[str, Any]:
    """A summary of how the user drives at decision points — counts by kind + provenance, and a few
    recent examples. The reviewable 'how I think' asset, for the user to read his own patterns back."""
    from ambient.store import judgments

    conn = _conn()
    try:
        _audit(conn, "my_judgments", "")
        s = judgments.summary(conn)
        s["recent"] = judgments.recent(conn, limit=10)
        return s
    finally:
        conn.close()


@mcp.tool()
def draft_judgment(kind: str, situation: str, chosen: str, rejected: str = "",
                   why: str = "", session_id: str | None = None) -> dict[str, Any]:
    """Draft a STRUCTURED decision record when the user makes a real judgment call — a redline, a taste
    call, a reframing, or a rebuild. YOU (the session that watched it happen) reconstruct the moment;
    the user certifies it later (batch review). This is the clean-capture replacement for raw-prompt
    logging — call it only at genuine decision points, not every turn.

      - kind: 'correction' (he redirects you) | 'taste' (calls something slop/off) | 'structure'
        (changes how the work is framed/decomposed) | 'rebuild' (scraps a local optimum to go far
        further — '3 steps back = 10 forward').
      - situation: what was being decided / the state at the moment.
      - rejected: the approach that was on the table that he steered AWAY from (the road not taken).
      - chosen: the direction he steered TOWARD (required).
      - why: his reasoning — the gold. Reconstruct it faithfully; do NOT invent a rationale.

    Lands in the `drafted` queue; only the user's certification makes it the clean taste oracle."""
    from ambient.store import judgments

    conn = _conn()
    try:
        _audit(conn, "draft_judgment", (kind or "")[:20])
        rid = judgments.draft(conn, {"kind": kind, "situation": situation, "chosen": chosen,
                                     "rejected": rejected, "why": why, "session_id": session_id})
        conn.commit()
        return {"drafted": bool(rid), "id": rid, "note": "awaiting your certification (batch review)"}
    except ValueError as e:
        return {"drafted": False, "error": str(e)}
    finally:
        conn.close()


@mcp.tool()
def list_drafts(limit: int = 50) -> dict[str, Any]:
    """The certify queue: structured decision records awaiting the user's verdict (legacy mined rows
    excluded). Read these in /judgment-review, then certify or discard each."""
    from ambient.store import judgments

    conn = _conn()
    try:
        _audit(conn, "list_drafts", "")
        return {"drafts": judgments.list_drafts(conn, limit)}
    finally:
        conn.close()


@mcp.tool()
def certify_judgment(judgment_id: int, verdict: str, edits: dict | None = None) -> dict[str, Any]:
    """The user's verdict on a drafted decision record (human-only — the sole path to the clean taste
    oracle). verdict='certify' accepts it (optionally with `edits` to context/steer/rejected/why to
    fix the reconstruction); verdict='discard' drops it. Correlated-bias guard: the model drafts,
    the user certifies."""
    from ambient.store import judgments

    conn = _conn()
    try:
        _audit(conn, "certify_judgment", f"{judgment_id}={verdict}")
        ok = judgments.certify(conn, judgment_id, verdict, edits)
        return {"certified": ok, "verdict": verdict}
    finally:
        conn.close()


# --- drive-like-me (Prize A: make the AI drive like the user) ---------------------------
# Read-only consumers of the judgment corpus + accepted styles. The self-critique is done BY the
# interactive session; these just supply grounded material. No hard block; nothing writes.

@mcp.tool()
def drive_preamble() -> dict[str, Any]:
    """The up-front "drive like the user" payload: his accepted operating styles + what he redlines +
    the self-check protocol to run before you declare done. Load this at session start to make the
    session drive like the user, hands-off."""
    from ambient.engine import drive_like_me

    conn = _conn()
    try:
        _audit(conn, "drive_preamble", "")
        return {"preamble": drive_like_me.preamble(conn)}
    finally:
        conn.close()


@mcp.tool()
def score_prompt(text: str) -> dict[str, Any]:
    """Calibrated P(this prompt/approach lands cleanly) from the dense outcome model trained on the user's
    REAL code-prompt outcomes (what actually produced clean edits vs corrections/errors). Use to sharpen
    a draft before sending. `{available: False}` until the model is trained + has beaten chance."""
    from ambient.drive import outcome

    conn = _conn()
    try:
        _audit(conn, "score_prompt", (text or "")[:50])
        if not outcome.is_promoted(conn):
            return {"available": False, "reason": "outcome model not trained/promoted yet"}
        return {"available": True, "score": outcome.predict(conn, text or "")}
    finally:
        conn.close()


@mcp.tool()
def score_approach(text: str) -> dict[str, Any]:
    """How much would the user ENDORSE this approach? From the revealed-preference reward (drive/endorse),
    which learns 'what the user approves' from his behavior (redlines/rebuilds/corrections vs clean-and-move-on)
    and is validated against his REAL grades (held-out ranking AUC). Distinct from score_prompt (which
    predicts clean LANDING, not approval).

    Use the score to RANK candidate approaches against each other and pick the one the user would most endorse
    — it is validated for ranking, not as an absolute pass/fail (the corpus skews endorse, so absolute
    values run high). `{available: False}` until the model ranks the real grades above chance."""
    from ambient.drive import endorse

    conn = _conn()
    try:
        _audit(conn, "score_approach", (text or "")[:50])
        if not endorse.is_promoted(conn):
            return {"available": False, "reason": "endorsement model not trained/promoted yet"}
        return {"available": True, "score": endorse.predict(conn, text or ""),
                "use": "ranking (compare approaches); not an absolute threshold"}
    finally:
        conn.close()


@mcp.tool()
def propose_plan(task: str) -> dict[str, Any]:
    """Grounding to propose a multi-agent ORCHESTRATION plan for `task` — the fan-out / verify-gate /
    plan-mode topology the user would drive at frontier scale (he under-fans-out; go wider where slices are
    independent). Returns: his task-relevant judgments + his CERTIFIED taste (highest trust), the
    measured topology priors (flagged underpowered), prompt-phrasing lifts, endorsed-but-under-executed
    frontier moves, and the 6-axis plan vocabulary.

    YOU author the concrete topology from this bundle (retrieval + your judgment — there is NO trained
    scorer), express it in the vocabulary axes, present it as SUGGESTIONS-with-caveats, then STOP for
    the user's explicit approval before dispatching a single subagent. Read-only."""
    from ambient.engine import orchestrate

    conn = _conn()
    try:
        _audit(conn, "propose_plan", (task or "")[:50])
        return orchestrate.grounding(conn, task or "")
    finally:
        conn.close()


@mcp.tool()
def record_plan_verdict(task: str, plan_text: str, topology: dict,
                        verdict: str, note: str | None = None) -> dict[str, Any]:
    """Bank the user's accept/reject verdict on a proposed orchestration plan — the ONLY plan-gold writer
    (his oracle). `topology` = the 6-axis dict {fan_out_width, depth, parallel_ratio, verify_gates,
    speculative_branches, task_count}. Feeds the deferred plan-scorer flywheel. Returns the plan_id."""
    from ambient.store import plans

    conn = _conn()
    try:
        _audit(conn, "record_plan_verdict", verdict)
        pid = plans.record(conn, task, plan_text, topology, verdict, note)
        conn.commit()
        return {"recorded": True, "plan_id": pid, "verdict": verdict}
    except ValueError as e:
        return {"recorded": False, "error": str(e)}
    finally:
        conn.close()


@mcp.tool()
def record_plan_outcome(plan_id: str, session_id: str | None = None,
                        note: str | None = None) -> dict[str, Any]:
    """Link an APPROVED plan to the session that executed it — the closed-loop instrument. Later joins
    the proposed topology to the ACTUAL topology + outcome that session produced (Track B). Returns id."""
    from ambient.store import plans

    conn = _conn()
    try:
        _audit(conn, "record_plan_outcome", (plan_id or "")[:16])
        rid = plans.record_outcome(conn, plan_id, session_id, note)
        conn.commit()
        return {"recorded": True, "id": rid}
    finally:
        conn.close()


@mcp.tool()
def record_drive_episode(session_id: str, ts: str, situation: str, prior_action: str,
                         user_action: str, action_class: str,
                         principle: str = "") -> dict[str, Any]:
    """Record a high-fidelity judgment EPISODE from a transcript — the /drive-extract Claude quality path.
    A decision point = what the AI had just done → the user's next move. Fields:
      - situation: one sentence, what was happening (ground it in the prior turn — do NOT invent).
      - prior_action: what the AI had just done (its text + tools), raw-ish.
      - user_action: the user's VERBATIM next prompt (the ground truth — copy it exactly, do not paraphrase).
      - action_class: one of continue/correct/commit/reproduce/review/fan_out/next_subtask/redline/
        rebuild/pivot/verify/approve/question.
      - principle: a short INFERRED 'why he steered this way' (an inference, never asserted as fact).
    Written as source='claude' (authoritative — refreshes any prior row for the same decision point)."""
    from ambient.store import episodes

    conn = _conn()
    try:
        _audit(conn, "record_drive_episode", (action_class or "")[:20])
        rid = episodes.record(conn, {
            "session_id": session_id, "ts": ts, "situation": situation,
            "prior_action": prior_action, "user_action": user_action,
            "action_class": action_class, "principle": principle or None, "source": "claude"})
        conn.commit()
        return {"recorded": rid is not None, "id": rid}
    except ValueError as e:
        return {"recorded": False, "error": str(e)}
    finally:
        conn.close()


@mcp.tool()
def redline_context() -> dict[str, Any]:
    """The user's REDLINE PATTERNS — the specific things he pushes back on (half-measures, unproven "it works"
    claims, AI slop, the wrong approach, over-engineering, copying instead of clean-room), grounded in his
    REAL past interventions. Call this before finishing substantial work, then honestly check your output
    against it: if it matches a pattern he'd redline, surface '⚠ the user — you might push back on this: <why>'
    and reconsider BEFORE declaring done. MEASURED LIVE (`ambient redline-eval`, 2026-07-29): precision
    0.273, recall 0.012 — it surfaced a warning before 6 of 492 real interventions. Treat it as UNPROVEN,
    not validated: the older "~43% recall / ~47% precision, held-out n=150" claim is unreproducible (its
    commit shipped no harness, dataset or split). Weight it as one weak signal, not as an oracle.
    Read-only. `{available: False}` until the redline corpus exists (run /drive-extract)."""
    from ambient.engine import redline

    conn = _conn()
    try:
        _audit(conn, "redline_context", "")
        d = redline.digest(conn)
        if not d["principles"]:
            return {"available": False, "reason": "no redline corpus yet (run /drive-extract)"}
        return {"available": True, "n_intervene": d["n_intervene"],
                "patterns": redline.digest_text(conn),
                "use": "check your output against these; surface + reconsider genuine matches only"}
    finally:
        conn.close()


@mcp.tool()
def ceiling_context(goal: str = "") -> dict[str, Any]:
    """The user's FRONTIER MOVES — the higher-rung techniques he ENDORSES but UNDER-executes (measured
    style-gaps ∩ his playbook; v1 is mainly `subagent-fan-out` — his stated weakness: "I only fan out
    4–5 agents"). The CEILING half of the standard: before finishing substantial work, check whether you
    went BIG ENOUGH — did this want a wider fan-out / a frontier move you skipped for the safe version? If
    so, surface '⬆ the user — go bigger here: <one-line>' and reconsider. Uses HIS endorsed values against his
    under-execution — never a new standard. Pass `goal` (one line: what you just built) and you also get
    `bolder` — the goal-raising brief for a bolder adjacent version of exactly that work.
    `{available: False}` if no under-executed move to nudge on."""
    from ambient.engine import ambition, ceiling

    conn = _conn()
    try:
        _audit(conn, "ceiling_context", "")
        text = ceiling.digest_text(conn)
        if not text:
            return {"available": False, "reason": "no under-executed frontier move right now"}
        out = {"available": True, "moves": text,
               "use": "did you go big enough? surface + reconsider a genuine 'go bigger', don't force it"}
        # THE ANTI-ORPHAN FOLD. `propose_bolder` (engine.ambition.bolder_brief) was correct, on disk, and
        # called by NOTHING — a tool that had to be remembered. It now rides the surface that already
        # self-fires on every substantive turn (this one, 99 calls), so it is EXERCISED rather than recalled.
        # No argument is required: an empty `goal` still runs it against the work just finished, because a
        # fold that only fires when the caller remembers to pass something is the same orphan again.
        # Only the one-line `bolder` string is carried — never `frontier_moves`, which would duplicate
        # `moves` verbatim — and only when the ceiling ALREADY had something to say, so a quiet turn costs
        # exactly zero extra tokens. `propose_bolder` stays a standalone tool for a named goal.
        try:
            out["bolder"] = ambition.bolder_brief(conn, (goal or "").strip() or "the work you just finished")["bolder"]
        except Exception:  # noqa: BLE001 — the ceiling nudge must survive a broken goal-raiser
            pass
        return out
    finally:
        conn.close()


@mcp.tool()
def reversibility_route(action_class: str, consume: bool = False) -> dict[str, Any]:
    """Pillar 5 — the oversight gate for an action = min(earned autonomy, what ROLLBACK permits, remaining
    outward VELOCITY budget). "Autonomy rises exactly as fast as rollback is provable." Returns
    {reversibility, gate, reason}: gate is approve_before (human-in-the-loop — required for anything
    IRREVERSIBLE/outward regardless of track record), monitor (human-on-the-loop — a compensable action
    that's earned autonomy), or auto (reversible + earned). Consult before an autonomous action to get the
    right human-oversight level; it composes the Stage-4 quantified ladder.

    Set consume=True ONLY when you are about to actually FIRE the outward action: that atomically spends
    one slot of the class's per-hour velocity budget, so a runaway loop cannot fire an earned + allowlisted
    outward class at machine speed after passing the static gates once. Leave it False to just ask."""
    from ambient.engine import reversibility

    conn = _conn()
    try:
        _audit(conn, "reversibility_route", action_class)
        return reversibility.route(conn, action_class, consume=consume)
    finally:
        conn.close()


@mcp.tool()
def register_compensator(action_class: str, compensator: str, verified: bool = False,
                         notes: str | None = None) -> dict[str, Any]:
    """Pillar 5 (saga) — register a compensating undo for an action-class so it can earn the COMPENSABLE tier
    (human-ON-the-loop / monitor) instead of always requiring approval. `compensator` = the reverse action.
    Pass verified=True ONLY after a real do→compensate→confirm round-trip proved the undo restores the original
    state — an unverified compensator earns nothing. This can NEVER rescue a hard-irreversible/outward action
    (send/push/wire/deploy stay approval-before regardless). Returns the stored record."""
    from ambient.store import saga

    conn = _conn()
    try:
        saga.register(conn, action_class, compensator, notes)
        if verified:
            saga.mark_verified(conn, action_class)
        conn.commit()
        _audit(conn, "register_compensator", f"{action_class}:{compensator[:40]}")
        return saga.get(conn, action_class) or {}
    finally:
        conn.close()


@mcp.tool()
def verify_agent_did(transcript_path: str, claimed: dict) -> dict[str, Any]:
    """Pillar 6 — verify what an agent ACTUALLY did from its raw Claude Code session JSONL, not its self-report.
    Pass the agent's transcript path + its CLAIMS ({"tests_run": bool, "edited": [<path substrings>]}). Returns
    per-claim corroboration from the log (the ground truth) + all_corroborated. An UNcorroborated claim ("I ran
    the tests" with no test command in the log) is a red flag — the agent over-claimed 'done'. Use it to check a
    fleet agent's stop-report against evidence instead of trusting what it says."""
    from ambient.engine import jsonl_verify

    conn = _conn()
    try:
        _audit(conn, "verify_agent_did", transcript_path[-60:])
        return jsonl_verify.verify(transcript_path, claimed or {})
    finally:
        conn.close()


@mcp.tool()
def seal_oracle(capability: str, oracle_ref: str, author: str, content: str, authority_token: str,
                notes: str | None = None) -> dict[str, Any]:
    """Pillar 5 — SEAL a ground-truth acceptance oracle for a capability BEFORE any candidate runs: pins the
    oracle's content hash + its author now, so a later candidate can neither weaken it nor claim it wrote it.
    `author` must be whoever authored the oracle (the user / a fixed test), NOT the candidate that will be judged.
    This is the ground-truth half that makes 24/7 promotion safe (Kitchen Loop's 'unbeatable tests').

    PRIVILEGED — requires the AUTHORITY TOKEN, for the same reason `designate_rewritable` does: `author` is a free
    string, so without a token a loop could seal an oracle IT wrote while typing "owner" in the author field, and
    the provenance-separation check would wave it through. The ordinary way to seal is the deliberate human ritual
    `ambient seal-oracle --capability X --oracle-file <path>`, which reads the file and defaults the author to the
    invoking user. Establish/reveal the token with `ambient authority-token`."""
    from ambient.store import oracle

    from ambient import authority

    conn = _conn()
    try:
        authority.require(authority_token, f"seal_oracle:{capability}")
        rec = oracle.seal(conn, capability, oracle_ref, author, content, notes)
        conn.commit()
        _audit(conn, "seal_oracle", f"{capability}:{author}")
        return rec
    except PermissionError as e:
        return {"error": str(e), "sealed": None}
    finally:
        conn.close()


@mcp.tool()
def promote_admit(capability: str, candidate_author: str, repo: str | None = None,
                  transcript_path: str | None = None, claimed: dict | None = None) -> dict[str, Any]:
    """Pillar 5 — the UNFAKEABLE promote gate: may this capability be promoted to higher autonomy? Admits only if
    a SEALED oracle exists, its content is UNTAMPERED (current hash == sealed hash), it is PROVENANCE-SEPARATED
    (its author != candidate_author — no self-authored judge), and — when a run log is given — the claimed pass is
    EXECUTION-GROUNDED (corroborated by the raw transcript, not self-reported). Fail-closed. Returns {admit,
    reasons, checks}. Consult before flipping any capability to auto in the always-on organism.

    NOTE: you do NOT supply the oracle's content. THIS SERVER re-reads it from the sealed `oracle_ref` (pass `repo`
    if that ref is repo-relative) — because a candidate that supplies the content can hand back the sealed bytes
    while the real oracle on disk sits gutted, which would make the untampered check theatre. The trusted read is
    the whole point of the check."""
    from ambient.engine import promote_gate
    from ambient.store import oracle as oracle_store

    conn = _conn()
    try:
        _audit(conn, "promote_admit", f"{capability}:{candidate_author}")
        sealed = oracle_store.get(conn, capability)
        content = ""            # no seal → let the gate emit its canonical "nothing sealed" refusal
        if sealed is not None:
            read = oracle_store.read_ref(sealed, base_dir=repo)
            if not read["ok"]:
                return {"admit": False, "reasons": [f"cannot source the sealed oracle for {capability!r} from a "
                                                    f"trusted location: {read['error']}"],
                        "checks": {"sealed": True, "trusted_read": False}, "sealed": sealed}
            content = read["content"]
        return promote_gate.admit(conn, capability, candidate_author, content, transcript_path, claimed)
    finally:
        conn.close()


@mcp.tool()
def deposit_elite(cell: str, solution: str, fitness: float, verified: bool,
                  descriptor: str | None = None, source_ref: str | None = None) -> dict[str, Any]:
    """Pillar 1 (positive QD / MAP-Elites) — try to place a VERIFIED solution as the elite of its behavioural cell
    (niche). Rejected unless verified=True (fitness must come from the grounded oracle, not self-report) and only
    replaces the incumbent if strictly fitter. Keeping one elite PER cell preserves diverse stepping-stones instead
    of collapsing to a single global best. Returns {admitted, replaced, ...}."""
    from ambient.store import qd_archive

    conn = _conn()
    try:
        out = qd_archive.deposit(conn, cell, solution, fitness, verified, descriptor, source_ref)
        conn.commit()
        _audit(conn, "deposit_elite", f"{cell}:admitted={out.get('admitted')}")
        return out
    finally:
        conn.close()


@mcp.tool()
def qd_map() -> dict[str, Any]:
    """Pillar 1 (positive QD) — the illuminated map: every behavioural cell's elite (fittest first) + coverage (how
    many niches are filled) + the global best. The positive complement to the dead_ends negative-knowledge store."""
    from ambient.store import qd_archive

    conn = _conn()
    try:
        return {"elites": qd_archive.elites(conn), "coverage": qd_archive.coverage(conn),
                "best": qd_archive.best(conn)}
    finally:
        conn.close()


@mcp.tool()
def admit_challenge(challenge: str, solve_score: float, parent_id: int | None = None) -> dict[str, Any]:
    """Pillar 1 (POET) — offer a challenge to the self-curriculum. Admitted ACTIVE only if its MEASURED solve-rate
    is in the goldilocks band (solvable but not trivial); otherwise stored as unsolved (too hard, parked) or
    too_easy (mastered). Returns {id, status, in_curriculum}."""
    from ambient.engine import poet

    conn = _conn()
    try:
        out = poet.admit(conn, challenge, solve_score, parent_id)
        conn.commit()
        _audit(conn, "admit_challenge", f"{out['status']}")
        return out
    finally:
        conn.close()


@mcp.tool()
def record_challenge_solution(challenge_id: int, solution: str, score: float,
                              new_solve_score: float | None = None) -> dict[str, Any]:
    """Pillar 1 (POET) — record a solution attempt on a curriculum challenge. Updates its best if strictly better
    and re-bands it on the latest measured solve-rate — a mastered challenge GRADUATES out of the active set (the
    signal to escalate). Returns {best_updated, status, graduated}."""
    from ambient.engine import poet

    conn = _conn()
    try:
        out = poet.record_solution(conn, challenge_id, solution, score, new_solve_score)
        conn.commit()
        _audit(conn, "record_challenge_solution", f"{challenge_id}:grad={out['graduated']}")
        return out
    finally:
        conn.close()


@mcp.tool()
def curriculum_working_set() -> dict[str, Any]:
    """Pillar 1 (POET) — the active goldilocks challenges to practise on now, plus the graduates (each a seed for a
    harder mutation — the escalation frontier)."""
    from ambient.engine import poet

    conn = _conn()
    try:
        return {"working_set": poet.working_set(conn), "graduates": poet.graduates(conn)}
    finally:
        conn.close()


@mcp.tool()
def propose_rubric(candidate: list) -> dict[str, Any]:
    """Pillar 1 (GEPA) — evaluate a CANDIDATE verifier rubric (a list of criterion strings) against the current one
    on a HELD-OUT split of the user's certified judgments. If it agrees with him better by the margin, it's recorded as
    a PROPOSAL for human ratification — never applied here (the judge is frozen). Returns the held-out scores +
    whether it was proposed. Fail-closed on thin gold."""
    from ambient.engine import gepa

    conn = _conn()
    try:
        out = gepa.propose(conn, list(candidate or []))
        conn.commit()
        _audit(conn, "propose_rubric", f"proposed={out.get('proposed')}")
        return out
    finally:
        conn.close()


@mcp.tool()
def ratify_rubric(proposal_id: int, ratified_by: str, approve: bool = True) -> dict[str, Any]:
    """Pillar 1 (GEPA) — a HUMAN lands (or declines) a proposed rubric change. This is the ONLY path that changes
    the verifier's rubric (the judge is frozen to the loop). approve=True ratifies it into the active rubric;
    approve=False rejects it. Call this yourself, the user, after reviewing the proposal's held-out evidence."""
    from ambient.engine import gepa

    conn = _conn()
    try:
        out = gepa.ratify(conn, proposal_id, ratified_by) if approve else gepa.reject(conn, proposal_id, ratified_by)
        conn.commit()
        _audit(conn, "ratify_rubric", f"{proposal_id}:approve={approve}")
        return out
    finally:
        conn.close()


@mcp.tool()
def pending_rubric_proposals() -> dict[str, Any]:
    """Pillar 1 (GEPA) — rubric changes GEPA has PROPOSED and that await your ratification, best held-out
    improvement first. Each carries the current-vs-candidate agreement scores that justify it."""
    from ambient.store import rubric

    conn = _conn()
    try:
        return {"pending": rubric.pending(conn), "active_rubric": rubric.get_active(conn)}
    finally:
        conn.close()


@mcp.tool()
def designate_rewritable(capability: str, designated_by: str, authority_token: str,
                         notes: str | None = None) -> dict[str, Any]:
    """Pillar 1 — open a capability to the self-rewrite loop. DEFAULT-DENY + PRIVILEGED: nothing may be rewritten by
    the loop until a human designates it here, and doing so requires the AUTHORITY TOKEN (an asserted `designated_by`
    is not enough — a loop can type any name). Establish/reveal the token with `ambient authority-token`; supply it
    yourself, deliberately, for each capability you're willing to open. An obvious judge/Standard capability stays
    frozen regardless. Returns the current allowlist (or refuses if the token is missing/invalid)."""
    from ambient.store import rewritable

    conn = _conn()
    try:
        rewritable.designate(conn, capability, designated_by, notes, authority_token=authority_token)
        conn.commit()
        _audit(conn, "designate_rewritable", f"{capability}:{designated_by}")
        return {"designated": capability, "allowlist": rewritable.listing(conn)}
    except PermissionError as e:
        return {"error": str(e), "designated": None}
    finally:
        conn.close()


@mcp.tool()
def allow_actuator(action_class: str, authority_token: str, note: str | None = None) -> dict[str, Any]:
    """Permit one OUTWARD action-class to reach an auto/monitor (actually-firing) gate. DEFAULT-DENY + PRIVILEGED:
    the actuator allowlist starts EMPTY, so no outward effect auto-fires until you add its exact class here — and
    that requires the AUTHORITY TOKEN. This is the explicit gate the audit requires before wiring any real outward
    actuator: an earned track record + the label heuristic are NOT sufficient on their own. Returns the allowlist."""
    from ambient.store import actuator

    conn = _conn()
    try:
        actuator.allow(conn, action_class, authority_token, note=note or "")
        conn.commit()
        _audit(conn, "allow_actuator", action_class)
        return {"allowed": action_class.strip().lower(), "allowlist": actuator.listing(conn)}
    except (PermissionError, ValueError) as e:
        return {"error": str(e), "allowed": None}
    finally:
        conn.close()


@mcp.tool()
def disallow_actuator(action_class: str, authority_token: str) -> dict[str, Any]:
    """Remove an outward class from the actuator allowlist (re-deny it). PRIVILEGED — requires the authority token."""
    from ambient.store import actuator

    conn = _conn()
    try:
        actuator.disallow(conn, action_class, authority_token)
        conn.commit()
        _audit(conn, "disallow_actuator", action_class)
        return {"disallowed": action_class.strip().lower(), "allowlist": actuator.listing(conn)}
    except PermissionError as e:
        return {"error": str(e)}
    finally:
        conn.close()


@mcp.tool()
def list_actuators() -> dict[str, Any]:
    """The outward action-classes a human has explicitly permitted to auto-fire (read-only; empty by default)."""
    from ambient.store import actuator

    conn = _conn()
    try:
        return {"allowlist": actuator.listing(conn)}
    finally:
        conn.close()


@mcp.tool()
def propose_self_rewrite(target_capability: str, new_content: str, rationale: str, author: str,
                         repo: str | None = None, transcript_path: str | None = None,
                         claimed: dict | None = None) -> dict[str, Any]:
    """Pillar 1 (capstone) — propose a rewrite of one of the system's OWN capabilities. Fail-closed at every step:
    the Standard / verifier / gate / oracle is FROZEN (auto-rejected — only a human changes the judge); a non-frozen
    target must pass the unfakeable promote gate (sealed + untampered + provenance-separated + execution-grounded)
    AND be rollback-governed (an irreversible target is recorded for a human to land, never auto-applied). Admitted →
    a new capability-archive version + evidence bundle; rejected → the dead move is remembered. Returns {verdict:
    frozen|rejected|admitted, reasons, evidence, new_version}.

    As with `promote_admit`, you do NOT supply the oracle's content — THIS SERVER re-reads it from the sealed
    `oracle_ref` (pass `repo` if that ref is repo-relative). A candidate that supplies its own judge's bytes can
    hand back the sealed ones while the real oracle sits gutted."""
    from ambient.engine import selfrewrite
    from ambient.store import oracle as oracle_store

    conn = _conn()
    try:
        sealed = oracle_store.get(conn, target_capability)
        content = ""            # no seal → the gate emits its canonical "nothing sealed" refusal
        if sealed is not None:
            read = oracle_store.read_ref(sealed, base_dir=repo)
            if not read["ok"]:
                return {"verdict": "rejected",
                        "reasons": [f"cannot source the sealed oracle for {target_capability!r} from a trusted "
                                    f"location: {read['error']}"]}
            content = read["content"]
        out = selfrewrite.propose(conn, target_capability, new_content, rationale, author,
                                  content, transcript_path, claimed)
        conn.commit()
        _audit(conn, "propose_self_rewrite", f"{target_capability}:{out['verdict']}")
        return out
    finally:
        conn.close()


@mcp.tool()
def may_speculate(action_class: str) -> dict[str, Any]:
    """Aggressive Waymo (speculation) — may we PRE-BUILD this predicted next action speculatively (to hide verify
    latency) while the current one is still being checked? Only YES for a reversible + recognised-internal op (a wrong
    guess is a free worktree discard). Never speculate an irreversible/outward action. Returns {ok, reason}."""
    from ambient.engine import speculate

    conn = _conn()
    try:
        return speculate.may_speculate(conn, action_class)
    finally:
        conn.close()


@mcp.tool()
def resolve_speculation(prediction_matched: bool, speculation_verified: bool) -> dict[str, Any]:
    """Aggressive Waymo (speculation) — commit or discard a speculative pre-build. COMMIT only if BOTH the prediction
    held (the speculated precondition was true once the current task resolved) AND the speculative build verified;
    otherwise DISCARD the isolated worktree (main untouched). Returns {commit, reason}."""
    from ambient.engine import speculate

    return speculate.resolve(bool(prediction_matched), bool(speculation_verified))


@mcp.tool()
def propose_bolder(goal: str) -> dict[str, Any]:
    """Aggressive Waymo (goal-raising) — after the asked build is certified, propose a BOLDER adjacent version seeded
    from the ceiling's real under-executed frontier moves (do more than asked). Build it speculatively; offer it only
    if it passes admit_bolder. Returns {goal, bolder, frontier_moves}."""
    from ambient.engine import ambition

    conn = _conn()
    try:
        return ambition.bolder_brief(conn, goal)
    finally:
        conn.close()


@mcp.tool()
def admit_bolder(verified: bool, taste_flagged: bool, buildable: bool) -> dict[str, Any]:
    """Aggressive Waymo (goal-raising) — should the bolder version be OFFERED to the user? Fail-closed: only if it
    VERIFIED (passed the oracle), the taste-surrogate did NOT flag it as slop/over-engineering, AND it's buildable
    (POET's minimal-criterion band — not fantasy). A failed bold bet is discarded, never shipped. Returns {offer, reason}."""
    from ambient.engine import ambition

    return ambition.admit(bool(verified), bool(taste_flagged), bool(buildable))


@mcp.tool()
def evolve_next_generation(prev_tournament_id: int, task: str, n: int = 8) -> dict[str, Any]:
    """Aggressive Waymo (evolution) — seed the NEXT generation's briefs from the previous generation's VERIFIED
    winners (softmax parent-selection ∝ exp(score); each brief asks to IMPROVE on a parent's approach). Start a new
    tournament with these briefs, build them, score them — repeat. Only oracle-passed candidates breed. Returns
    {tournament_id, briefs, prev_best}. Track the best-score history across generations and pass it to
    evolution_status to know when to reset an island or stop (converged)."""
    from ambient.engine import evolve, tournament
    from ambient.store import tournament as store

    conn = _conn()
    try:
        briefs = evolve.seed_next_generation(conn, prev_tournament_id, task, n)
        tid = store.start(conn, task, tournament.scouts.task_signature(task), len(briefs))
        _audit(conn, "evolve_next_generation", f"gen from {prev_tournament_id}")
        return {"tournament_id": tid, "briefs": briefs,
                "prev_best": evolve.best_score(conn, prev_tournament_id)}
    finally:
        conn.close()


@mcp.tool()
def evolution_status(best_score_history: list) -> dict[str, Any]:
    """Aggressive Waymo (evolution) — given the per-generation best-score history, decide whether to keep going. The
    orchestrator calls this each generation: `reset_island` = the lineage has stagnated (reseed the worst island from
    the champion); `converged` = the GLOBAL best has plateaued (stop — diminishing returns, spend the budget
    elsewhere). Returns {reset_island, converged}."""
    from ambient.engine import evolve

    hist = [float(x) for x in (best_score_history or [])]
    return {"reset_island": evolve.should_reset_island(hist), "converged": evolve.converged(hist),
            "generations": len(hist), "best": max(hist) if hist else 0.0}


@mcp.tool()
def start_tournament(task: str, n: int = 8) -> dict[str, Any]:
    """Aggressive Waymo (best-of-N) — start a same-task competition: get N=8-10 DIVERSE implementation briefs (distinct
    stances) for `task`. Build each fully in an isolated worktree (Agent isolation='worktree'), score each through the
    cascade + cub-critic, then call record_tournament_candidate per build and select_tournament_winner. Generate
    abundantly; the verifier picks the winner. Returns {tournament_id, briefs}."""
    from ambient.engine import scouts, tournament
    from ambient.store import tournament as store

    conn = _conn()
    try:
        briefs = tournament.briefs(task, n)
        tid = store.start(conn, task, scouts.task_signature(task), len(briefs))
        _audit(conn, "start_tournament", f"{task[:40]}:n={len(briefs)}")
        return {"tournament_id": tid, "briefs": briefs}
    finally:
        conn.close()


@mcp.tool()
def record_tournament_candidate(tournament_id: int, approach: str, cascade_result: dict, built_by: str,
                                scored_by: str, critic_verdict: dict | None = None,
                                branch: str | None = None) -> dict[str, Any]:
    """Aggressive Waymo (best-of-N) — record one built candidate's INDEPENDENTLY-measured results. Verified (eligible
    to win) requires ALL of: the cascade PASSED, the cub-critic AFFIRMATIVELY passed it (a present non-refuting
    verdict — absence is not a pass), AND separation of duty — `scored_by` (who ran the cascade+critic) must differ
    from `built_by` (the builder), so a builder can't self-score its own build. TRUST BOUNDARY: cascade_result +
    critic_verdict must be REAL runs by the independent scorer, not the builder's self-report — the engine enforces
    the separation + the affirmative-pass shape, not that the numbers are truthful. Returns {candidate_id, verified}."""
    from ambient.engine import tournament
    from ambient.store import tournament as store

    conn = _conn()
    try:
        sc = tournament.score(cascade_result or {}, critic_verdict or {})
        rec = store.record_candidate(conn, tournament_id, approach, sc["score"], sc["verified"], branch,
                                     {"cascade": cascade_result, "critic": critic_verdict},
                                     built_by=built_by, scored_by=scored_by)
        _audit(conn, "record_tournament_candidate", f"{tournament_id}:{approach[:20]}:v={rec['verified']}")
        return {"candidate_id": rec["id"], "verified": rec["verified"], "reason": rec["reason"], "score": sc["score"]}
    finally:
        conn.close()


@mcp.tool()
def select_tournament_winner(tournament_id: int, task: str) -> dict[str, Any]:
    """Aggressive Waymo (best-of-N) — pick the ELITE among VERIFIED candidates, mark the winner + discard the rest,
    and harvest the losers' approaches into the scout pool. If NO candidate passed verification, there is no winner
    (the whole population failed — retry or escalate; never ship a loser). Returns {winner, softmax_weights, harvested}."""
    from ambient.engine import tournament

    conn = _conn()
    try:
        sel = tournament.select_winner(conn, tournament_id)
        if sel.get("winner"):
            from ambient.store import tournament as store
            store.set_winner(conn, tournament_id, sel["winner"]["id"])
            sel["harvested"] = tournament.harvest_losers(conn, task, sel.get("harvest", []))
        _audit(conn, "select_tournament_winner", f"{tournament_id}:winner={bool(sel.get('winner'))}")
        return sel
    finally:
        conn.close()


@mcp.tool()
def verify_depth(action_class: str, files_touched: int = 0, novel: bool = False) -> dict[str, Any]:
    """Aggressive Waymo (risk-proportional verification) — how HARD to verify this action? Returns {up_to, lane,
    reason}. A cheaply-reversible, small, familiar change gets the FAST lane (static+tests, skip the expensive
    adversarial gauntlet — the undo backstop covers it); anything irreversible / high-scope / novel gets the FULL
    gauntlet. Consult before spending verification effort so N=8-10 competition stays affordable and routine work is
    fast. Default-safe: unknown → full."""
    from ambient.engine import cascade

    conn = _conn()
    try:
        return cascade.depth_for(conn, action_class, files_touched, novel)
    finally:
        conn.close()


@mcp.tool()
def set_brace(run_id: str, goal: str, invariants: list | None = None, thresholds: dict | None = None,
              scout_budget: int = 4) -> dict[str, Any]:
    """Braced Core (front-load) — pin a run's rigid core ONCE: the goal, the invariants that must hold, the escalation
    thresholds (scope_files_cap / scope_actions_cap / scope_tokens_cap — override the checkpoint defaults for THIS
    run), and how many scouts to fan out per phase. The run then executes autonomously against this; the surrogate
    keeps the goal fixed while re-framing the approach, and only meaningful branches escalate to the user."""
    from ambient.store import brace

    conn = _conn()
    try:
        b = brace.set_brace(conn, run_id, goal, list(invariants or []), thresholds or {}, scout_budget)
        _audit(conn, "set_brace", f"{run_id}:{goal[:40]}")
        return b
    finally:
        conn.close()


@mcp.tool()
def check_drift(run_id: str, state_summary: str, violated_invariants: list | None = None) -> dict[str, Any]:
    """Braced Core (stabilizer) — has a long run DRIFTED from its brace? Pass what the core is currently doing +
    any braced invariant you've detected is contradicted. A drift is a MEANINGFUL BRANCH (escalate) — the run has
    wandered from what the user front-loaded. Fail-open: no brace → not drifted."""
    from ambient.engine import stabilize

    conn = _conn()
    try:
        out = stabilize.check(conn, run_id, state_summary, list(violated_invariants or []))
        _audit(conn, "check_drift", f"{run_id}:drifted={out['drifted']}")
        return out
    finally:
        conn.close()


@mcp.tool()
def checkpoint_decision(action_class: str, context: str = "", run_id: str | None = None,
                        record: bool = True) -> dict[str, Any]:
    """Braced Core — the MEANINGFUL-BRANCH FILTER: at a checkpoint, should the run CLEAR (keep going) or ESCALATE to
    the user? Escalates ONLY on his three tripwires — irreversible/outward action, big cumulative scope/cost (per-run
    budget), or genuinely novel territory (no encoded precedent / near a known dead-end). Taste + verifier-agreement
    are NOT escalate axes (the surrogate applies those itself). Returns {decision: clear|reframe|escalate, axis,
    reason, checks}. record=True logs it for calibration. Consult this instead of asking the user 'next?'."""
    from ambient.engine import checkpoint

    conn = _conn()
    try:
        out = checkpoint.classify(conn, action_class, context, run_id, record=record)
        conn.commit()
        _audit(conn, "checkpoint_decision", f"{action_class}:{out['decision']}")
        return out
    finally:
        conn.close()


@mcp.tool()
def bump_run_budget(run_id: str, files: int = 0, actions: int = 0, tokens: int = 0) -> dict[str, Any]:
    """Braced Core — add to a run's cumulative budget (files touched / actions / tokens) so the checkpoint filter's
    scope/cost axis can escalate on the RUN total, not just the current step. Call as the core does work."""
    from ambient.store import checkpoint_ledger

    conn = _conn()
    try:
        return checkpoint_ledger.bump(conn, run_id, files, actions, tokens)
    finally:
        conn.close()


@mcp.tool()
def start_run(run_id: str, goal: str, plan: list, invariants: list | None = None,
              thresholds: dict | None = None) -> dict[str, Any]:
    """Autonomous Loop — front-load a run: set the brace (goal + invariants + per-run caps) AND persist the decomposed
    work-item DAG. `plan` = a list of {key, title, detail?, deps?:[keys], capability?} (deps reference other items'
    keys). `capability` names the SEALED ORACLE the item will be judged against at merge time — set it here, before
    any builder runs, so the bar is fixed in advance; an item with no capability can never be merged. Returns
    the work-item ids + the initial ready-set. The driver (/autoloop) then iterates via loop_next_step. Resumable:
    the DAG lives in the DB, so a fresh session picks up the same run_id where the last left off."""
    from ambient.store import brace as brace_store, run as run_store

    conn = _conn()
    try:
        brace_store.set_brace(conn, run_id, goal, invariants=invariants, thresholds=thresholds)
        ids = run_store.add_plan(conn, run_id, plan)
        _audit(conn, "start_run", f"{run_id}:{len(ids)} items")
        return {"run_id": run_id, "item_ids": ids, "ready": run_store.ready_set(conn, run_id)}
    except ValueError as e:
        return {"error": str(e), "run_id": run_id}
    finally:
        conn.close()


@mcp.tool()
def loop_next_step(run_id: str, iteration: int, recent_failed_attempts: list | None = None) -> dict[str, Any]:
    """Autonomous Loop — the master per-tick decision for the driver. Checks the HARD breakers FIRST (budget, then
    loop-health/thrash), then returns {action, reason, ...}: 'halt' (stop the run — record + escalate), 'done' (DAG
    drained), 'escalate' (frontier blocked on meaningful branches), 'wait' (work in flight), or 'dispatch' (build the
    returned ready work-items in parallel worktrees). Poll this every iteration; obey 'halt' — it is not a nag."""
    from ambient.engine import loop as loop_engine

    conn = _conn()
    try:
        return loop_engine.next_step(conn, run_id, iteration=iteration,
                                     recent_failed_attempts=recent_failed_attempts or [])
    except Exception as e:   # noqa: BLE001 — a driver-tool failure must be a visible HALT, not a silent crash
        return {"action": "halt", "reason": f"loop_next_step failed → fail-closed halt: {e!r}"}
    finally:
        conn.close()


@mcp.tool()
def loop_advance_item(item_id: int, cascade_result: dict, built_by: str, scored_by: str,
                      critic_verdict: dict | None = None, checkpoint_decision: dict | None = None,
                      transcript_path: str | None = None, claimed: dict | None = None,
                      worktree_branch: str | None = None) -> dict[str, Any]:
    """Autonomous Loop — record a built+verified work-item's outcome and advance its status. Verified (→ done) requires
    ALL of: the cascade PASSED, the cub-critic AFFIRMATIVELY passed (absence ≠ pass), AND separation of duty —
    `scored_by` (who ran the cascade+critic) must be NAMED and DIFFERENT from `built_by` (the builder). A checkpoint
    ESCALATE overrides a green build (meaningful branch → escalated); self-scored/unknown-provenance evidence fails
    closed (never done). Otherwise retry (→ pending) up to the attempt cap, then → dead. Call `bump_run_budget` with
    the HARNESS-measured subagent tokens BEFORE this so the breaker sees real spend. Returns {status, reason, score?}.

    Supply `transcript_path` (the builder's Claude Code session JSONL) + `claimed` ({"tests_run": true, "edited":
    [...]}) so the pass is EXECUTION-GROUNDED — checked against the raw log, not the cascade dict. A supplied
    transcript that fails to corroborate fails closed. Only a grounded item is ever eligible for bin/flower-merge;
    an item advanced without one is `done` but permanently unmergeable."""
    from ambient.engine import loop as loop_engine
    from ambient.store import run as run_store

    conn = _conn()
    try:
        run_store.record_attempt(conn, item_id)
        return loop_engine.advance_item(conn, item_id, cascade_result=cascade_result, built_by=built_by,
                                        scored_by=scored_by, critic_verdict=critic_verdict,
                                        checkpoint_decision=checkpoint_decision,
                                        transcript_path=transcript_path, claimed=claimed,
                                        worktree_branch=worktree_branch)
    except ValueError as e:
        return {"error": str(e), "item_id": item_id}
    finally:
        conn.close()


@mcp.tool()
def run_progress(run_id: str) -> dict[str, Any]:
    """Autonomous Loop — a run's progress snapshot (totals by status, runnable/in-flight counts, complete flag) plus
    the live budget-breaker reading. Read-only; use it to resume or to report where a run stands."""
    from ambient.engine import budget
    from ambient.store import run as run_store

    conn = _conn()
    try:
        return {"progress": run_store.progress(conn, run_id),
                "items": run_store.items(conn, run_id),
                "budget": budget.budget_exhausted(conn, run_id)}
    finally:
        conn.close()


@mcp.tool()
def deposit_petal(run_id: str, kind: str, payload: dict, petal: str | None = None,
                  item_id: int | None = None) -> dict[str, Any]:
    """The Flower — a petal drops its output into the streaming pool as it lands (concurrent, no barrier). kind ∈
    candidate | idea (a scout what-if → a new stance) | refutation (a critic falsification → a dead-end) | node (a
    speculator's pre-built next node). The selector (flower_tick) drains these. Returns the pool id.

    A `candidate` payload is {item_id, cascade_result, critic_verdict, built_by, scored_by, worktree_branch,
    transcript_path, claimed}. `transcript_path` + `claimed` are REQUIRED in practice: cascade_result is a dict the
    session writes about itself and costs nothing to fake, so the flower will not advance an item unless the raw
    Claude Code session JSONL at `transcript_path` corroborates `claimed` (which must assert {"tests_run": true},
    optionally {"edited": [...]}). No transcript, a vacuous claim, or a log that shows no green test runner → the
    item does NOT go done. `worktree_branch` is the branch bin/flower-merge will later merge — only if the promote
    gate admits it, and only onto a flower/ integration branch."""
    from ambient.store import petal_pool

    conn = _conn()
    try:
        pid = petal_pool.deposit(conn, run_id, kind, payload, petal=petal, item_id=item_id)
        return {"pool_id": pid}
    except ValueError as e:
        return {"error": str(e)}
    finally:
        conn.close()


@mcp.tool()
def flower_tick(run_id: str, iteration: int, recent_failed_attempts: list | None = None) -> dict[str, Any]:
    """The Flower — one turn of the CONTINUOUS center. Checks the STEM first (kill switch + global day ceiling, then
    the per-run breaker), then drains the pool: advances verified candidates, and returns cross-pollination work for
    you to dispatch — reseed_stances (ideas → new builders), dead_ended (refutations → routed around), staged_nodes
    (speculator pre-builds). action ∈ halt|done|dispatch|wait|escalate. Poll this continuously; obey halt."""
    from ambient.engine import flower

    conn = _conn()
    try:
        return flower.select_tick(conn, run_id, iteration=iteration,
                                  recent_failed_attempts=recent_failed_attempts or [])
    except Exception as e:  # noqa: BLE001 — a tick failure is a visible HALT, not a silent crash
        return {"action": "halt", "reason": f"flower_tick failed → fail-closed halt: {e!r}"}
    finally:
        conn.close()


@mcp.tool()
def halt_flower(reason: str = "manual") -> dict[str, Any]:
    """The Flower KILL SWITCH — stop every bloom, petal, and selector tick immediately. No token required; stopping is
    never gated. Use resume_flower (token-required) to re-open. Returns the control status."""
    from ambient.store import flower_control

    conn = _conn()
    try:
        flower_control.halt(conn, reason)
        _audit(conn, "halt_flower", reason)
        return flower_control.status(conn)
    finally:
        conn.close()


@mcp.tool()
def resume_flower(authority_token: str) -> dict[str, Any]:
    """The Flower — re-open after a halt. PRIVILEGED: requires the authority token (a killed flower / self-improve
    petal cannot resume itself). Returns the control status or an error."""
    from ambient.store import flower_control

    conn = _conn()
    try:
        flower_control.resume(conn, authority_token)
        _audit(conn, "resume_flower", "resumed")
        return flower_control.status(conn)
    except PermissionError as e:
        return {"error": str(e)}
    finally:
        conn.close()


@mcp.tool()
def flower_status() -> dict[str, Any]:
    """The Flower — is it halted, and today's GLOBAL spend against the day ceiling (tokens/$/blooms). Read-only."""
    from ambient.engine import budget
    from ambient.store import flower_control

    conn = _conn()
    try:
        return {"control": flower_control.status(conn), "global_budget": budget.global_exhausted(conn)}
    finally:
        conn.close()


@mcp.tool()
def surface_flower_escalation(run_id: str) -> dict[str, Any]:
    """The Flower — push a bloom's escalation/halt into the catch layer the user already drains (menubar / /ambient), so
    an unattended (or unwatched) bloom's meaningful branches reach him instead of rotting in a transcript. Deduped per
    run; fires ONLY when the run needs a human. The driver calls this at escalate/halt. Returns {catch_id} or nothing."""
    from ambient.engine import flower_surface, loop as loop_engine

    conn = _conn()
    try:
        cid = flower_surface.surface(conn, loop_engine.run_report(conn, run_id))
        conn.commit()
        return {"surfaced": cid} if cid else {"surfaced": None, "reason": "clean or already surfaced"}
    finally:
        conn.close()


@mcp.tool()
def loop_report(run_id: str) -> dict[str, Any]:
    """Autonomous Loop — the ONE batched surface for the user (the ~2-touchpoint model): what got done + merged, what
    ESCALATED (meaningful branches, batched), what died, what's blocked, budget spend, and an honest `needs_human`
    completeness flag (never reads green while anything is unresolved). Surface this at a halt/escalate/done."""
    from ambient.engine import loop as loop_engine

    conn = _conn()
    try:
        return loop_engine.run_report(conn, run_id)
    finally:
        conn.close()


@mcp.tool()
def propose_goals(top: int = 10) -> dict[str, Any]:
    """Autonomous Loop — mine the brain's measured signals (automatable friction, under-executed ceiling moves,
    recurring rule-violations) into candidate GOALS parked in the inbox for the user to approve. The second work-source
    (front-loaded braces are the first). Returns {proposed counts, pending queue}. Approval (not this) is the gate."""
    from ambient.engine import propose_goals as pg

    conn = _conn()
    try:
        return pg.propose(conn, top=top)
    finally:
        conn.close()


@mcp.tool()
def goal_inbox(top: int = 20) -> dict[str, Any]:
    """Autonomous Loop — the pending auto-proposed goals awaiting the user's approve/reject (read-only)."""
    from ambient.store import goal_inbox as gi

    conn = _conn()
    try:
        return {"pending": gi.pending(conn, top=top)}
    finally:
        conn.close()


@mcp.tool()
def approve_goal(goal_id: int, authority_token: str) -> dict[str, Any]:
    """Autonomous Loop — PRIVILEGED: greenlight an auto-proposed goal to enter the loop. Requires the AUTHORITY TOKEN
    (an auto-generated goal must not be able to self-approve — the alignment gate). Returns the approved goal; the
    driver then front-loads it via start_run. Establish/reveal the token with `ambient authority-token`."""
    from ambient.store import goal_inbox as gi

    conn = _conn()
    try:
        return gi.approve(conn, goal_id, authority_token)
    except (PermissionError, ValueError) as e:
        return {"error": str(e), "goal_id": goal_id}
    finally:
        conn.close()


@mcp.tool()
def reject_goal(goal_id: int, note: str | None = None) -> dict[str, Any]:
    """Autonomous Loop — decline an auto-proposed goal (no token needed to say NO). It won't be re-surfaced."""
    from ambient.store import goal_inbox as gi

    conn = _conn()
    try:
        gi.reject(conn, goal_id, note)
        return {"rejected": goal_id}
    finally:
        conn.close()


@mcp.tool()
def record_checkpoint_outcome(decision_id: int, resolution: str) -> dict[str, Any]:
    """Braced Core — the user's later verdict on a logged checkpoint decision, so the filter calibrates: for an ESCALATE,
    'warranted' (worth his time) or 'false_alarm' (a nag); for a CLEAR, 'safe' or 'undone' (a miss). Returns the
    running calibration (over_escalation_rate, miss_rate, and the hard miss_rate_irreversible which must stay 0)."""
    from ambient.store import checkpoint_ledger

    conn = _conn()
    try:
        ok = checkpoint_ledger.record_outcome(conn, decision_id, resolution)
        _audit(conn, "record_checkpoint_outcome", f"{decision_id}:{resolution}")
        return {"recorded": ok, "calibration": checkpoint_ledger.calibration(conn)}
    finally:
        conn.close()


@mcp.tool()
def dispatch_scouts(task: str, k: int = 4) -> dict[str, Any]:
    """Braced Core / generative scouts — get K scout BRIEFS for a task, each a distinct generative angle (alt_path /
    add_on / tangent / design). Dispatch these as NON-AWAITED Task subagents (agents/scout.md) so they explore
    ALONGSIDE the core without blocking it; collect their strict-JSON ideas and call deposit_scout_ideas. Scouts are
    generative ('here's another door'), NOT adversarial."""
    from ambient.engine import scouts

    conn = _conn()
    try:
        _audit(conn, "dispatch_scouts", f"{task[:50]}:k={k}")
        return {"briefs": scouts.brief(task, k), "task_signature": scouts.task_signature(task)}
    finally:
        conn.close()


@mcp.tool()
def deposit_scout_ideas(task: str, ideas: list, proposer: str | None = None) -> dict[str, Any]:
    """Fold a scout wave's returned ideas into the pool (deduped, scored). Each idea: {kind, idea_text, rationale?,
    testable_gain?}. `proposer` = which scout produced them (recorded so the auto-integrate gate can require an
    INDEPENDENT verifier). Returns how many landed + the current pool for the task."""
    from ambient.engine import scouts
    from ambient.store import scout_ideas as store

    conn = _conn()
    try:
        n = scouts.deposit(conn, task, list(ideas or []), proposer=proposer)
        _audit(conn, "deposit_scout_ideas", f"{task[:40]}:+{n}")
        return {"deposited": n, "pool": store.for_task(conn, scouts.task_signature(task))}
    finally:
        conn.close()


@mcp.tool()
def scout_ideas(task: str) -> dict[str, Any]:
    """The generative idea pool relevant to a running build (highest-score first) — what the core pulls from as it
    works. Ideas the auto-integrate gate folded in show status='integrated' with evidence."""
    from ambient.engine import scouts
    from ambient.store import scout_ideas as store

    conn = _conn()
    try:
        return {"pool": store.for_task(conn, scouts.task_signature(task)), "summary": store.summary(conn)}
    finally:
        conn.close()


@mcp.tool()
def consider_scout_idea(kind: str, idea_text: str, verified_by: str,
                        evidence: dict | None = None) -> dict[str, Any]:
    """The AUTO-INTEGRATE GATE (fail-closed). Fold a scout idea into the run ONLY if it was independently measured:
    `verified_by` = who ran the measurement (must NOT be the scout that proposed it — a scout can't certify its own
    idea), and `evidence` = a measurement record with a `check` (what was run) and a `result` (the outcome), not
    prose. The gate enforces independence + a structured record + that the idea exists; it does NOT re-run the
    benchmark, so verified_by must be a real independent measurer (for an unfakeable result, put a jsonl_verify-able
    transcript in evidence). Without this the idea stays surface-only for the user's verdict."""
    from ambient.engine import scouts

    conn = _conn()
    try:
        out = scouts.consider(conn, kind, idea_text, verified_by, evidence)
        conn.commit()
        _audit(conn, "consider_scout_idea", f"{kind}:integrated={out['integrated']}")
        return out
    finally:
        conn.close()


@mcp.tool()
def record_scout_verdict(signature: str, verdict: str, note: str | None = None) -> dict[str, Any]:
    """The user's verdict on a scouted idea: 'pursue' (→ route to /plan) | 'park' | 'no'. Won't override an idea the gate
    already auto-integrated. Returns the open pool."""
    from ambient.store import scout_ideas as store

    conn = _conn()
    try:
        ok = store.record_verdict(conn, signature, verdict, note)
        _audit(conn, "record_scout_verdict", f"{signature}:{verdict}")
        return {"recorded": ok, "open": store.list_open(conn)}
    finally:
        conn.close()


@mcp.tool()
def register_capability(name: str, kind: str, ref: str, content: str, authority: str, scope: str,
                        mutability: str, provenance: str, recoverability: str,
                        actionability: str) -> dict[str, Any]:
    """Pillar 5 — register a capability (kind: tool|agent|skill|dead_end) in the unified VERSIONED archive with
    its six provenance axes: authority(human|orchestrator|auto), scope(local|repo|external), mutability(read_only|
    mutating), provenance(human|generated|imported), recoverability(reversible|compensable|irreversible),
    actionability(informational|actionable). Unchanged content is idempotent; a change appends a new version
    (lineage kept for replay/drift audit). The catalog Stage-6 self-rewrite reasons over."""
    from ambient.store import capability

    conn = _conn()
    try:
        rec = capability.register(conn, name, kind, ref, content,
                                  {"authority": authority, "scope": scope, "mutability": mutability,
                                   "provenance": provenance, "recoverability": recoverability,
                                   "actionability": actionability})
        conn.commit()
        _audit(conn, "register_capability", f"{kind}:{name}")
        return rec
    finally:
        conn.close()


@mcp.tool()
def search_capabilities(kind: str | None = None, authority: str | None = None, scope: str | None = None,
                        mutability: str | None = None, provenance: str | None = None,
                        recoverability: str | None = None, actionability: str | None = None,
                        sync_dead_ends: bool = False) -> dict[str, Any]:
    """Pillar 5 — search the unified capability archive (latest version of each), filtered by kind and/or any
    provenance axis (e.g. recoverability='irreversible' to list every dangerous capability, mutability='read_only'
    to list safe ones). Set sync_dead_ends=True to first fold fundamental negative-knowledge into the catalog.
    Returns {results: [...], count}."""
    from ambient.store import capability

    conn = _conn()
    try:
        synced = capability.sync_dead_ends(conn) if sync_dead_ends else 0
        if synced:
            conn.commit()
        res = capability.search(conn, kind=kind, authority=authority, scope=scope, mutability=mutability,
                                provenance=provenance, recoverability=recoverability, actionability=actionability)
        _audit(conn, "search_capabilities", kind or "all")
        return {"results": res, "count": len(res), "dead_ends_synced": synced}
    finally:
        conn.close()


@mcp.tool()
def action_autonomy(action_class: str) -> dict[str, Any]:
    """Pillar 6 (quantified autonomy ladder) — may this action-class AUTO-execute, or only PROPOSE? Returns
    {level: 'propose'|'auto', reason, metrics}. 'auto' only when the class's own track record clears EVERY
    numeric threshold (accept-rate, edit-rate, avg-edit, confidence, undo-rate) AND it's not on the hard
    NEVER-auto list (push / send / delete / deploy / spend — irreversible or outward, never auto). Check this
    before an autonomous action; a `propose` means surface it to the user. Never grants auto on thin data or an undo history."""
    from ambient.engine import action_autonomy as _aa

    conn = _conn()
    try:
        _audit(conn, "action_autonomy", action_class)
        return _aa.action_autonomy(conn, action_class)
    finally:
        conn.close()


@mcp.tool()
def record_action_outcome(action_class: str, outcome: str, edit_distance: float | None = None,
                          confidence: float | None = None) -> dict[str, Any]:
    """Record the user's verdict on a proposed action so the quantified ladder (action_autonomy) can learn per class.
    outcome: 'approved' (accepted as-is — the strong signal) | 'edited' (accepted after the user edited — pass
    edit_distance 0..1) | 'rejected' | 'undone' (a prior accept reversed — trust-destroying). This is how an
    action-class earns (or loses) auto-execute over time."""
    from ambient.store import action_trust

    conn = _conn()
    try:
        _audit(conn, "record_action_outcome", f"{action_class}:{outcome}")
        action_trust.record_outcome(conn, action_class, outcome, edit_distance, confidence)
        return {"recorded": True, "action_class": action_class, "outcome": outcome}
    except ValueError as e:
        return {"recorded": False, "error": str(e)}
    finally:
        conn.close()


@mcp.tool()
def requisite_variety(generator_variety: int, verifier_variety: int, margin: float = 1.0) -> dict[str, Any]:
    """Pillar 3 (Ashby's Law) — is the VERIFIER keeping pace with the GENERATOR? Fan-out/stronger models multiply
    generator variety (distinct candidate behaviors); a fixed verifier silently falls behind and starts rubber-
    stamping. Pass generator_variety (proxy: fan-out width × distinct approaches) and verifier_variety (distinct
    independent checks: grounded + oracles + property/equiv + refuters + peer verifiers). Returns keeps_pace and,
    if not, the two levers: RATCHET (add checks — grow the violation→hook ladder) or ATTENUATE (narrow the
    generator). Consult before widening a fan-out so verification never silently outruns the checks."""
    from ambient.engine import ashby

    conn = _conn()
    try:
        _audit(conn, "requisite_variety", f"gen={generator_variety} ver={verifier_variety}")
        return ashby.requisite_variety(generator_variety, verifier_variety, margin)
    finally:
        conn.close()


@mcp.tool()
def verifier_agreement(verdicts: list[str], split_threshold: float = 1.0) -> dict[str, Any]:
    """Pillar 3 — corroborate a no-oracle (taste/design) call across k>=2 INDEPENDENT verifiers (e.g. cub-
    reviewer + critic + a quorum re-derivation). Returns the majority call, the agreement fraction, and
    escalate=True on a split. A disagreement is a LOW-CONFIDENCE signal to route to a stronger check — for this
    system, a machine ORACLE (keel-equiv / grounded checks), not a vote. IMPORTANT: this does NOT judge which
    verifier is right and assigns NO blame to the minority (a lone dissenter may be the correct one — no oracle-
    free method can tell). It never overrides an oracle; it only says 'they disagree → look harder'."""
    from ambient.engine import peerpredict

    conn = _conn()
    try:
        _audit(conn, "verifier_agreement", f"{len(verdicts)} verifiers")
        return peerpredict.agreement(verdicts, split_threshold)
    finally:
        conn.close()


@mcp.tool()
def sharpen_next() -> dict[str, Any]:
    """Pillar 4 (anti-entropy): manufacture a deliberate-practice REP from the user's own decision history so the
    Standard TRAINS his taste rather than letting it atrophy. Returns the next rep with the outcome WITHHELD —
    either a `judgment_compare` (two approaches, "which is stronger and WHY?") or an `episode_predict` ("predict
    your call"). Present it to the user, capture his prediction + reasoning, then call `sharpen_answer` to reveal &
    score. Empty until certified judgments / episodes accrue. Read-only (creating a rep is idempotent)."""
    from ambient.engine import sharpen as sharpen_engine

    conn = _conn()
    try:
        _audit(conn, "sharpen_next", "")
        rep = sharpen_engine.next_rep(conn)
        return {"rep": rep, "calibration": _sharpen_cal(conn)} if rep else {"rep": None}
    finally:
        conn.close()


@mcp.tool()
def sharpen_answer(rep_id: int, prediction: str, why: str | None = None) -> dict[str, Any]:
    """Record the user's prediction on a sharpen rep (+ his reasoning) and REVEAL the withheld outcome — the moment
    that closes the prediction→outcome loop and etches taste. Returns {correct, actual, predicted}. A MISMATCH
    is the highest-signal event (his taste drifted or the old call was wrong); his `why` becomes new taste data."""
    from ambient.store import sharpen

    conn = _conn()
    try:
        _audit(conn, "sharpen_answer", str(rep_id))
        res = sharpen.record_answer(conn, rep_id, prediction, why)
        res["calibration"] = _sharpen_cal(conn)
        return res
    finally:
        conn.close()


def _sharpen_cal(conn) -> dict[str, Any]:
    from ambient.store import sharpen
    return sharpen.calibration(conn)


@mcp.tool()
def dead_ends(task: str, limit: int = 8) -> dict[str, Any]:
    """The negative-knowledge log (LAW 5): approaches ALREADY TRIED for work like `task` and WHY they failed
    — so you don't re-attempt a known dead end. Call this BEFORE choosing an approach on a non-trivial task.
    Each hit carries why_failed and `fundamental` (1 = don't retry this shape at all; 0 = incidental, a
    different attempt might pass). Ranked by relevance to `task`. Read-only. Empty until dead-ends accrue."""
    from ambient.store import deadends

    conn = _conn()
    try:
        _audit(conn, "dead_ends", task[:80])
        deadends.from_episodes(conn)                    # auto-populate from abandoned approaches, then recall
        return {"dead_ends": deadends.relevant(conn, task, limit)}
    finally:
        conn.close()


@mcp.tool()
def record_dead_end(task_signature: str, approach: str, why_failed: str,
                    fundamental: bool = False, source: str = "manual") -> dict[str, Any]:
    """Record an approach that FAILED, so a future turn doesn't repeat it (LAW 5). `why_failed` is REQUIRED
    (a reasonless dead-end is noise that would wrongly block a valid retry). Set `fundamental=True` only when
    the approach SHAPE is wrong (don't retry it), not for a transient/incidental failure. Good sources: a
    keel/cub `refuted`/`grounded_fail` verdict, or a wrong turn you just backed out of."""
    from ambient.store import deadends

    conn = _conn()
    try:
        _audit(conn, "record_dead_end", task_signature[:80])
        rid = deadends.record(conn, {"task_signature": task_signature, "approach": approach,
                                     "why_failed": why_failed, "fundamental": int(fundamental),
                                     "source": source})
        return {"recorded": True, "id": rid}
    except ValueError as e:
        return {"recorded": False, "error": str(e)}
    finally:
        conn.close()


@mcp.tool()
def violation_report(rescan: bool = True, limit: int = 12) -> dict[str, Any]:
    """Principles the user keeps having to enforce by hand (LAW 6) — the SAME principle he repeatedly has to
    intervene on (redline/rebuild/pivot/correct), so the soft nudge isn't holding. The friction-observer's
    twin: recurring friction → a tool; a recurring rule-VIOLATION → a harness-enforced HOOK (the rung the
    model can't ignore). (Not gated on the gate's `flagged` field — that's its true-positive predicate.)
    Ranked by count × mechanizability; only a MECHANIZABLE principle (one a deterministic hook can check)
    can be promoted — the rest are surfaced as "recurring, needs a human rule". Surface these and ask which
    to promote (a `promote` routes to /plan for a SUPERVISED hook build). `rescan` re-mines the episodes
    first. Nothing auto-generates or wires a hook."""
    from ambient.engine import violations as violations_engine
    from ambient.store import violations as violations_store

    conn = _conn()
    try:
        _audit(conn, "violation_report", str(limit))
        if rescan:
            violations_engine.scan(conn)
        return {"open": violations_store.list_open(conn, limit), "summary": violations_store.summary(conn)}
    finally:
        conn.close()


@mcp.tool()
def record_violation_verdict(principle_id: str, verdict: str, note: str | None = None) -> dict[str, Any]:
    """The user's verdict on a surfaced violation: 'promote' (he wants it enforced by a hook → route to /plan to
    build it, supervised) or 'no'. The human oracle — his promote-rate is the ladder's precision signal.
    The ONLY write; no hook is built or wired without this + his /plan approval (gated, never auto-ship)."""
    from ambient.store import violations as violations_store

    conn = _conn()
    try:
        _audit(conn, "record_violation_verdict", verdict)
        ok = violations_store.record_verdict(conn, principle_id, verdict, note)
        return {"recorded": ok, "verdict": verdict}
    except ValueError as e:
        return {"recorded": False, "error": str(e)}
    finally:
        conn.close()


@mcp.tool()
def friction_report(rescan: bool = True, limit: int = 12) -> dict[str, Any]:
    """Repeated AUTOMATABLE frictions the observer noticed in the user's build work — the boring high-frequency
    stuff a tool could kill (the `source setup-sqlcipher.sh` dance, repeated command sequences, recurring
    intents). Ranked by count × time-saved × automatability (noise like bare `cd`/`continue` is filtered).
    This is the opportunity-detector at the NOTICE rung: surface these to the user and ask which he wants built
    (a `want_it` routes to /plan). `rescan` re-mines transcripts first. Read-only unless rescan (which just
    refreshes candidate counts). Nothing auto-builds."""
    from ambient.engine import friction as friction_engine
    from ambient.store import friction as friction_store

    conn = _conn()
    try:
        _audit(conn, "friction_report", str(limit))
        if rescan:
            friction_engine.scan(conn, limit_files=150)
        return {"open": friction_store.list_open(conn, limit), "summary": friction_store.summary(conn)}
    finally:
        conn.close()


@mcp.tool()
def record_friction_verdict(signature: str, verdict: str, note: str | None = None) -> dict[str, Any]:
    """The user's verdict on a surfaced friction: 'want_it' (he wants a tool for it → route to /plan to build)
    or 'no'. The human oracle — his want-rate is the observer's precision signal (are the frictions it
    surfaces real opportunities?). The ONLY write; nothing builds without this + his /plan approval."""
    from ambient.store import friction as friction_store

    conn = _conn()
    try:
        _audit(conn, "record_friction_verdict", verdict)
        ok = friction_store.record_verdict(conn, signature, verdict, note)
        return {"recorded": ok, "verdict": verdict}
    except ValueError as e:
        return {"recorded": False, "error": str(e)}
    finally:
        conn.close()


@mcp.tool()
def check_judgment(context: str, limit: int = 8) -> dict[str, Any]:
    """Before declaring work done, retrieve past judgment moments to self-critique: "am I about to
    repeat something the user corrected before?" Pass a one-line summary of your work/plan as `context`.
    Returns `matches` (past redlines that OVERLAP your work — the relevant ones, ranked by `score`)
    and `recent` (background patterns with NO overlap). ONLY act on `matches`: silently fix a STRONG
    match + note it, surface a weaker one; NEVER silently fix based on a `recent` item. No matches →
    proceed. Read-only; never hard-block, never interrupt the user."""
    from ambient.engine import drive_like_me

    conn = _conn()
    try:
        _audit(conn, "check_judgment", (context or "")[:60])
        return {"relevant": drive_like_me.relevant(conn, context or "", limit)}
    finally:
        conn.close()


@mcp.tool()
def mirror() -> dict[str, Any]:
    """The user's grounded self-portrait as an orchestrator (Prize B — get better). Surfaces his
    MECHANICAL inefficiencies (never judges his judgment): `gaps` (styles he endorses but under-does,
    biggest first), `recurring` (what he repeatedly steers the AI on — candidates to encode as a
    redline), `under_used` (higher-rung frontier moves he under-executes), and `top_leverage` (the
    1-3 highest-leverage things to focus on). Read-only; pull-based — call when he wants to review."""
    from ambient.engine import mirror as mirror_engine

    conn = _conn()
    try:
        _audit(conn, "mirror", "")
        return mirror_engine.mirror(conn)
    finally:
        conn.close()


@mcp.tool()
def record_teacher_output(task: str, output: str) -> dict[str, Any]:
    """Log a high-quality output YOU (interactive Claude) produced and the user approved,
    as a teacher example to distill into his local twin. Call after he approves a
    /twin-inbox draft: `task` = what was asked, `output` = the approved final text.
    This is how the small local model learns to match Claude on the user's recurring tasks."""
    from ambient.store import distill

    conn = _conn()
    try:
        _audit(conn, "record_teacher_output", task[:60])
        n = distill.record(conn, task, output, "claude")
        conn.commit()
        return {"recorded": bool(n)}
    finally:
        conn.close()


@mcp.tool()
def record_decision(company: str, decision: str, rationale: str = "",
                    confidence: float | None = None, source: str = "claude") -> dict[str, Any]:
    """Log the user's deal call into his LOCAL decision journal so it can be resurfaced + scored
    later. `decision`: pass|invest|follow|diligence|track. Call ONLY after the user confirms the
    call — source it from the Affinity stage, a Granola transcript, or his words. Local-only
    write; nothing leaves the machine, nothing is written externally."""
    from ambient.store import decisions, entities

    conn = _conn()
    try:
        _audit(conn, "record_decision", f"{company}={decision}")
        eid = entities.find_by_text(conn, company)
        n = decisions.record(conn, company, decision, rationale, confidence, source, eid)
        conn.commit()
        return {"recorded": bool(n), "company": company, "decision": decision}
    finally:
        conn.close()


@mcp.tool()
def record_decision_outcome(decision_id: int, outcome: str, was_right: bool,
                            source: str = "harmonic") -> dict[str, Any]:
    """Write back the verified OUTCOME of a past deal decision (fetched via Harmonic/Affinity)
    to the user's LOCAL decision journal, so Ambient can score his judgment. Call after a
    decision_review catch once you've confirmed what actually happened. Local-only write."""
    from ambient.store import decisions

    conn = _conn()
    try:
        _audit(conn, "record_decision_outcome", f"{decision_id}={was_right}")
        ok = decisions.record_outcome(conn, decision_id, outcome, was_right, source)
        conn.commit()
        return {"recorded": ok, "decision_id": decision_id}
    finally:
        conn.close()


@mcp.tool()
def decision_review() -> dict[str, Any]:
    """The user's deal-judgment scorecard: hit-rate by decision type (calibration over reviewed
    calls) + the decisions currently due for an outcome check. Read-only."""
    from ambient.store import decisions

    conn = _conn()
    try:
        _audit(conn, "decision_review")
        return {"calibration": decisions.calibration_stats(conn),
                "due_for_review": decisions.due_for_review(conn),
                "summary": decisions.summary(conn)}
    finally:
        conn.close()


@mcp.tool()
def autonomy_status() -> dict[str, Any]:
    """Review what Ambient's twin has done AUTONOMOUSLY (internal catch actions only —
    re-rank / pre-stage / dismiss; never external writes), its earned trust rung, and the
    recent action log. Use to keep oversight; pass a log_id to autonomy_undo to reverse one."""
    from ambient.engine import autonomy

    conn = _conn()
    try:
        _audit(conn, "autonomy_status")
        return autonomy.summary(conn)
    finally:
        conn.close()


@mcp.tool()
def autonomy_undo(log_id: int) -> dict[str, Any]:
    """Reverse one autonomous action (from autonomy_status's log). Restores the prior
    state and signals the twin it overreached (lowering its earned trust)."""
    from ambient.engine import autonomy

    conn = _conn()
    try:
        _audit(conn, "autonomy_undo", str(log_id))
        return {"undone": autonomy.undo(conn, log_id), "log_id": log_id}
    finally:
        conn.close()


@mcp.tool()
def get_catch(catch_id: str | None = None) -> dict[str, Any]:
    """The full context bundle behind a surfaced catch (latest if no id). {} if none."""
    conn = _conn()
    try:
        _audit(conn, "get_catch", catch_id or "latest")
        row = q.catch_by_id(conn, catch_id) if catch_id else q.latest_catch(conn)
        if row is None:
            return {}
        return json.loads(row["payload"])
    finally:
        conn.close()


_TOOLS = [current_focus, whats_open, recall_recent_activity, activity_timeline,
          my_stats, context_for, search_history, what_i_usually_do, get_catch,
          grade_catch, code_projects, resume_project, my_prompts,
          what_works, best_prompts, improve_prompt, find_prior_work, recall,
          twin_context, list_catches, record_teacher_output,
          autonomy_status, autonomy_undo,
          record_decision, record_decision_outcome, decision_review]


def build_http(host: str = "127.0.0.1", port: int = 8766,
               auth=None, auth_server_provider=None,
               public_url: str | None = None) -> FastMCP:
    """A FastMCP instance configured for the remote Streamable HTTP transport,
    with the same ambient tools and optional OAuth."""
    kwargs: dict = {"host": host, "port": port, "streamable_http_path": "/mcp"}
    if auth is not None:
        kwargs["auth"] = auth
    if auth_server_provider is not None:
        kwargs["auth_server_provider"] = auth_server_provider
    if public_url:
        # Behind Tailscale Funnel the Host header is the public hostname, which
        # the DNS-rebinding guard rejects unless allowlisted. Auth is the real
        # boundary; allow the funnel host + localhost.
        from urllib.parse import urlparse

        from mcp.server.transport_security import TransportSecuritySettings

        ph = urlparse(public_url).hostname or ""
        kwargs["transport_security"] = TransportSecuritySettings(
            allowed_hosts=[ph, f"{ph}:443", f"{ph}:{port}",
                           "127.0.0.1", f"127.0.0.1:{port}",
                           "localhost", f"localhost:{port}"],
            allowed_origins=[public_url, f"https://{ph}"],
        )
    m = FastMCP("ambient", **kwargs)
    for fn in _TOOLS:
        m.tool()(fn)
    return m


def run(http: bool = False, host: str = "127.0.0.1", port: int = 8766,
        issuer: str | None = None) -> None:
    db.init()  # ensure schema exists before serving
    if not http:
        mcp.run()
        return
    if issuer:  # OAuth-protected remote connector (claude.ai)
        import sys

        from ambient.mcp import remote

        pw = remote.ensure_passphrase()
        if pw:
            print(f"\n  Ambient connector consent passphrase: {pw}\n  "
                  f"(enter this when authorizing in Claude; shown once)\n",
                  file=sys.stderr)
        auth, provider = remote.oauth_components(issuer)
        m = build_http(host, port, auth=auth, auth_server_provider=provider,
                       public_url=issuer)
        remote.add_consent_route(m, provider)
        m.run(transport="streamable-http")
    else:       # plain HTTP (local testing only)
        build_http(host, port).run(transport="streamable-http")
