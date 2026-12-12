"""Curated, NON-SENSITIVE feed for the Railway dashboard.

Whitelist-only: this builds the snapshot the device pushes to the cloud. It must
NEVER include raw capture — no window titles, OCR text, keystrokes, or tokens.
Only connector-derived meetings, catch *summaries*, and aggregates. The
test-suite asserts no raw text leaks here.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

from ambient.store import queries as q


def build_feed(conn: sqlite3.Connection) -> dict:
    now = q.utc_now()
    week_ago = q.iso_z(now - timedelta(days=7))

    meetings = [
        {"title": m["title"], "start": m["start"], "end": m["end"],
         "attendees": json.loads(m["attendees"] or "[]")}
        for m in conn.execute(
            'SELECT title, start, "end", attendees FROM enrichments '
            'WHERE kind="calendar_event" AND "end" >= ? ORDER BY start LIMIT 50',
            (q.iso_z(now - timedelta(hours=12)),),
        ).fetchall()
    ]

    catches = [
        {"headline": c["headline"], "entity": c["entity"], "trigger": c["trigger"],
         "created_at": c["created_at"], "status": c["status"]}
        for c in conn.execute(
            "SELECT ca.headline, ca.trigger, ca.created_at, ca.status, "
            "       en.canonical AS entity "
            "FROM catches ca LEFT JOIN entities en ON en.id = ca.entity_id "
            "ORDER BY ca.created_at DESC LIMIT 50"
        ).fetchall()
    ]

    # Engaged active minutes per app (idle-excluded) — not raw foreground dwell.
    from ambient.engine import daily_stats

    time_by_app = daily_stats.app_active_minutes(conn, week_ago)[:20]

    entities = [
        {"name": r["canonical"], "last_seen": r["last_seen"], "activity": r["c"]}
        for r in conn.execute(
            "SELECT en.canonical, MAX(e.ts) AS last_seen, COUNT(*) AS c "
            "FROM entities en JOIN events e ON e.entity_id = en.id "
            "WHERE e.ts >= ? GROUP BY en.id ORDER BY last_seen DESC LIMIT 30",
            (week_ago,),
        ).fetchall()
    ]

    # Daily scorecards (aggregates only — no raw text) for the trends view.
    from ambient.engine import daily_stats

    daily = daily_stats.get_range(conn, days=14)

    # Claude Code build signal — aggregates only (project names + counts; NO prompt
    # text, NO titles). what_works examples are stripped before they reach the cloud.
    from ambient.engine import code as code_engine
    from ambient.engine import prompts as prompts_engine

    bt = conn.execute(
        "SELECT COUNT(*) AS sessions, COALESCE(SUM(prompts),0) AS prompts, "
        "COALESCE(SUM(commands),0) AS commands, COALESCE(SUM(edits),0) AS edits "
        "FROM code_sessions").fetchone()
    ww = prompts_engine.what_works(conn)
    patterns = [{"pattern": p["pattern"], "effective_rate": p["effective_rate"],
                 "lift": p["lift"], "n": p["n"]} for p in ww["patterns"]]
    build_stats = {
        "projects": code_engine.projects(conn, limit=12),
        "health": code_engine.project_health(conn),
        "totals": {"sessions": bt["sessions"], "prompts": bt["prompts"],
                   "commands": bt["commands"], "edits": bt["edits"]},
        "what_works": {"baseline": ww["baseline"], "n": ww["n"], "patterns": patterns},
    }

    return {
        "generated_at": q.iso_z(now),
        "meetings": meetings,
        "catches": catches,
        "time_by_app": time_by_app,
        "entities": entities,
        "daily_stats": daily,
        "build_stats": build_stats,
    }
