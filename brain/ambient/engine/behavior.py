"""The behavioral model: aggregate labeled sessions into "I do XX in YY at ZZ"
patterns the system (and Claude) can reason over.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict

from ambient.store import entities

_WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _slot(hour: int | None) -> str:
    if hour is None:
        return "any time"
    if hour < 6:
        return "overnight"
    if hour < 12:
        return "morning"
    if hour < 17:
        return "afternoon"
    if hour < 21:
        return "evening"
    return "night"


def usual_behavior(conn: sqlite3.Connection, app: str | None = None,
                   weekday: int | None = None, hour: int | None = None,
                   limit: int = 20) -> dict:
    where = ["action IS NOT NULL"]
    params: list = []
    if app:
        where.append("app_name LIKE ?"); params.append(f"%{app}%")
    if weekday is not None:
        where.append("weekday = ?"); params.append(weekday)
    if hour is not None:
        where.append("hour BETWEEN ? AND ?"); params.extend([hour - 1, hour + 1])

    rows = conn.execute(
        f"SELECT app_name, action, weekday, hour, entity_id, dwell_seconds "
        f"FROM sessions WHERE {' AND '.join(where)}", params,
    ).fetchall()

    agg: dict = defaultdict(lambda: {"count": 0, "hours": Counter(),
                                     "weekdays": Counter(), "entities": Counter(),
                                     "dwell": 0})
    for r in rows:
        a = agg[(r["app_name"], r["action"])]
        a["count"] += 1
        a["dwell"] += r["dwell_seconds"] or 0
        if r["hour"] is not None:
            a["hours"][r["hour"]] += 1
        if r["weekday"] is not None:
            a["weekdays"][r["weekday"]] += 1
        if r["entity_id"]:
            a["entities"][r["entity_id"]] += 1

    patterns = []
    for (app_name, action), a in sorted(
            agg.items(), key=lambda x: -x[1]["count"])[:limit]:
        ents = [entities.canonical_for(conn, e) for e, _ in a["entities"].most_common(5)]
        ents = [e for e in ents if e and not entities.is_generic(e)][:3]
        top_hour = a["hours"].most_common(1)[0][0] if a["hours"] else None
        patterns.append({
            "app": app_name,
            "action": action,
            "when": _slot(top_hour),
            "typical_hours": [h for h, _ in a["hours"].most_common(3)],
            "weekdays": [_WD[w] for w, _ in a["weekdays"].most_common(3)],
            "times_seen": a["count"],
            "entities": [e for e in ents if e],
        })
    return {"patterns": patterns, "sessions_analyzed": len(rows)}
