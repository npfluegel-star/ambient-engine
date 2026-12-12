"""Assemble a ContextBundle for a catch.

Pulls the entity's recent activity, related meetings, and (if available)
semantic hits + an LLM-written summary, into the bundle shape the MCP
`get_catch` tool and the surfacing UI consume.
"""

from __future__ import annotations

import json
import sqlite3
import uuid

from ambient.engine import embed
from ambient.llm import ollama_client
from ambient.store import entities, queries as q


def _catch_id() -> str:
    return str(uuid.uuid4())


def _suggested_prompt(trigger: str, entity: str, meeting_title: str | None) -> str:
    if trigger == "meeting_reentry" and meeting_title:
        return (f"Draft follow-up notes for the {entity} meeting "
                f"'{meeting_title}', and flag any open items or commitments.")
    if trigger == "routine":
        return (f"It's about when I usually work on {entity}. Brief me on the "
                f"latest and tee up the next step.")
    if trigger == "dropped_thread":
        return (f"I left {entity} unfinished. Remind me where I was and what's "
                f"still open, and help me close it out.")
    if trigger == "decision_prompt":
        return (f"Did I pass on {entity} or is it still live? Pull the Affinity stage + "
                f"last Granola call, confirm my call + rationale with me, then log it via "
                f"record_decision. Don't log anything until I confirm.")
    return (f"Bring me up to speed on {entity}: what's the latest, "
            f"what's open, and what should I do next?")


def _summary(entity: str, activity: list, meetings: list, headline: str) -> str:
    fallback = headline
    if not ollama_client.available():
        return fallback
    # Window titles are unbounded length — fit() them to a char budget so a few long
    # titles can't overflow the small context window.
    titles = ollama_client.fit(
        "; ".join(a["window_title"] for a in activity[:6] if a["window_title"]), 1500)
    mtg = ollama_client.fit(
        "; ".join(m["title"] for m in meetings[:4] if m.get("title")), 600)
    prompt = (
        f"In 1-2 terse sentences for a VC, summarise the context for '{entity}'. "
        f"Recent activity: {titles or 'none'}. Meetings: {mtg or 'none'}. "
        f"No preamble."
    )
    return ollama_client.generate(prompt, num_predict=120) or fallback


def build(
    conn: sqlite3.Connection,
    *,
    trigger: str,
    entity_id: int,
    headline: str,
    rationale: str,
    window_from: str,
    window_to: str,
    meetings: list[dict] | None = None,
    lookback_days: int = 14,
) -> dict:
    entity = entities.canonical_for(conn, entity_id) or "this"
    meetings = meetings or []
    rows = q.events_for_entity(conn, entity_id, q.ago(lookback_days * 24 * 60),
                               limit=20)
    activity = [
        {"when": r["ts"], "app": r["app_name"] or r["app"],
         "window_title": r["window_title"], "dwell_seconds": r["dwell_seconds"]}
        for r in rows
    ]
    meeting_title = meetings[0]["title"] if meetings else None
    return {
        "catch_id": _catch_id(),
        "trigger": trigger,
        "headline": headline,
        "entity": entity,
        "rationale": rationale,
        "window": {"from": window_from, "to": window_to},
        "related_meetings": meetings,
        "recent_activity": activity,
        "semantic_hits": embed.semantic_search(conn, entity, k=8),
        "suggested_prompt": _suggested_prompt(trigger, entity, meeting_title),
        "summary": _summary(entity, activity, meetings, headline),
        "status": "new",
        "schema_v": 1,
    }


def meeting_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"], "title": row["title"],
        "start": row["start"], "end": row["end"],
        "source": row["source"],
        "attendees": json.loads(row["attendees"] or "[]"),
    }
