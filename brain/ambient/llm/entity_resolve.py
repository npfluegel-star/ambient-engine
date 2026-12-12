"""Resolve free text (window titles) to entities.

Rules-first (alias substring match); optional LLM proposal of a new entity name
when nothing matches and Ollama is available. The LLM path is best-effort — if
it's down, resolution simply returns None and the event stays unresolved.
"""

from __future__ import annotations

import sqlite3

from ambient.llm import ollama_client
from ambient.store import entities

_PROPOSE_PROMPT = (
    "From this window title, extract the single primary company, person, or "
    "project it is about, as a short canonical name (e.g. 'Acme Corp'). "
    "If there is no clear entity, reply exactly NONE. Title: {title}\nName:"
)


def resolve(conn: sqlite3.Connection, text: str,
            aliases: list[tuple[str, int]] | None = None) -> int | None:
    return entities.find_by_text(conn, text, aliases)


def propose(title: str) -> str | None:
    """Ask the local LLM for a canonical entity name. None if unavailable/none."""
    out = ollama_client.generate(_PROPOSE_PROMPT.format(title=title), num_predict=24)
    if not out:
        return None
    name = out.splitlines()[0].strip().strip('"').strip()
    if not name or name.upper() == "NONE" or len(name) > 60:
        return None
    return name
