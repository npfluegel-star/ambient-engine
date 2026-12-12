"""The "the user twin" persona — composes the existing data layers (voice recall, the
measured what-works prompting profile, and live focus) into ONE model-agnostic
bundle that grounds an interactive Claude session in how the user actually works,
writes, and decides.

The twin is interactive Claude + this context, NOT a trained weight — the project
already proved "data + retrieval > the weak fine-tune." Read-only and fail-safe:
any missing source degrades to empty rather than raising, so the persona never
crashes a Claude session.
"""

from __future__ import annotations

import sqlite3


def _focus(conn: sqlite3.Connection) -> dict | None:
    """What the user is doing right now — frontmost app/window/entity (or None)."""
    from ambient.store import entities, queries as q

    try:
        row = q.latest_event(conn)
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        ent = entities.canonical_for(conn, row["entity_id"]) if row["entity_id"] else None
    except sqlite3.Error:
        ent = None
    return {
        "app": row["app_name"] or row["app"],
        "window_title": row["window_title"],
        "entity": ent,
        "since": row["ts"],
    }


def compose_persona(conn: sqlite3.Connection, task: str,
                    query: str | None = None) -> dict:
    """A grounding bundle for "be the user" on `task`. `query` (defaults to `task`)
    drives the voice recall. Every field is independently fail-safe."""
    from ambient.engine import prompts, retrieval

    term = (query or task or "").strip()
    try:
        voice = retrieval.retrieve(conn, term) if term else []
    except sqlite3.Error:
        voice = []
    try:
        tips, exemplars = prompts.rewrite_guidance(conn)
    except sqlite3.Error:
        tips, exemplars = [], []
    try:
        best = prompts.best_prompts(conn, term or None, limit=5)
    except sqlite3.Error:
        best = []
    return {
        "task": task,
        "voice_refs": voice,            # real reference points (how he's written/decided)
        "prompting_tips": tips,         # measured phrasings that work for him
        "exemplar_prompts": exemplars,  # a few of his best prompts (style reference)
        "best_prompts": best,
        "driving_styles": accepted_styles(conn),  # how he drives (accepted operating principles)
        "current_focus": _focus(conn),  # what he's doing right now
    }


def style_preamble(conn: sqlite3.Connection) -> str:
    """The user's accepted driving styles as an injectable 'drive like the user' system-prompt block —
    usable by ANY agent, not just Claude memory. Empty string if none / on error."""
    try:
        styles = accepted_styles(conn)
    except sqlite3.Error:
        return ""
    if not styles:
        return ""
    lines = ["How the user drives — apply these as operating defaults:"]
    for s in styles:
        if s.get("principle"):
            lines.append(f"- {s['principle']}")
    return "\n".join(lines)


def accepted_styles(conn: sqlite3.Connection, limit: int = 50) -> list[dict]:
    """The user's ACCEPTED driving-style principles — the operating heuristics he graded 'keep',
    each with its measured evidence note. Fail-safe: empty on any error. This is the always-on
    'how the user drives' payload folded into the persona."""
    try:
        from ambient.store import styles
        return [
            {"principle": s.get("principle"), "kind": s["kind"],
             "consistency": s.get("consistency"), "frequency": s.get("frequency"),
             "evidence": (s.get("evidence") or {}).get("note")}
            for s in styles.accepted(conn, limit)
        ]
    except sqlite3.Error:
        return []
