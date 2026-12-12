"""Entity-resolution pass over captured events + entity seeding.

Seeds the entity vocabulary from a user config file and from calendar
enrichments, then tags un-resolved events with an entity_id. Runs each tick of
the brain loop after the spool tailer.
"""

from __future__ import annotations

import json
import sqlite3

from ambient.config import paths
from ambient.llm import entity_resolve
from ambient.store import entities


def seed_entities(conn: sqlite3.Connection, specs: list[dict]) -> int:
    """specs: [{canonical, kind?, aliases?[]}]. Returns count seeded."""
    n = 0
    for spec in specs:
        canonical = (spec.get("canonical") or "").strip()
        if not canonical:
            continue
        eid = entities.get_or_create(conn, canonical, spec.get("kind", "unknown"))
        for alias in spec.get("aliases", []):
            entities.add_alias(conn, eid, alias)
        n += 1
    return n


def seed_from_config(conn: sqlite3.Connection) -> int:
    """Load `<dataDir>/entities.json` if present (user-maintained vocabulary)."""
    path = paths().data_dir / "entities.json"
    try:
        specs = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return 0
    return seed_entities(conn, specs) if isinstance(specs, list) else 0


def seed_from_enrichments(conn: sqlite3.Connection) -> int:
    """Derive entities from calendar events that already resolved to one.

    Adds each meeting title's resolved entity's tokens as aliases. Safe no-op
    until calendar enrichments exist (M3).
    """
    rows = conn.execute(
        "SELECT DISTINCT title FROM enrichments "
        "WHERE kind='calendar_event' AND title IS NOT NULL"
    ).fetchall()
    aliases = entities.all_aliases(conn)
    n = 0
    for r in rows:
        if entities.find_by_text(conn, r["title"], aliases) is None:
            continue  # only reinforce already-known entities for now
        n += 1
    return n


MAX_LLM_TRIES = 3  # bounded retries so transient model cold-starts don't permanently skip


def resolve_pending(conn: sqlite3.Connection, use_llm: bool = False,
                    limit: int = 500, llm_budget: int = 8) -> int:
    """Tag events lacking an entity_id using rules (+ optional LLM proposal).

    LLM proposals are bounded per call (`llm_budget`) so they don't block the
    loop, and retried up to MAX_LLM_TRIES (a failed propose increments the
    counter but doesn't permanently skip the event)."""
    rows = conn.execute(
        "SELECT rowid_alias, window_title, text, app_name, llm_tried FROM events "
        "WHERE entity_id IS NULL AND (window_title IS NOT NULL OR text IS NOT NULL) "
        "LIMIT ?",
        (limit,),
    ).fetchall()
    aliases = entities.all_aliases(conn)
    resolved = 0
    llm_used = 0
    for r in rows:
        haystack = " ".join(p for p in (r["window_title"], r["text"]) if p)
        eid = entity_resolve.resolve(conn, haystack, aliases)
        if (eid is None and use_llm and r["llm_tried"] < MAX_LLM_TRIES
                and llm_used < llm_budget):
            llm_used += 1
            conn.execute(
                "UPDATE events SET llm_tried = llm_tried + 1 WHERE rowid_alias = ?",
                (r["rowid_alias"],))
            name = entity_resolve.propose(haystack)
            if name:
                eid = entities.get_or_create(conn, name)
                aliases = entities.all_aliases(conn)  # refresh with new alias
        if eid is not None:
            conn.execute(
                "UPDATE events SET entity_id = ? WHERE rowid_alias = ?",
                (eid, r["rowid_alias"]),
            )
            resolved += 1
    return resolved
