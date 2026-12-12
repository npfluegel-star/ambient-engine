"""Phase 3 — Affinity CRM draft (PROPOSAL ONLY).

Drafts a CRM note from what Ambient saw around a meeting. The brain NEVER writes to
Affinity — the catch carries a DRAFT; interactive Claude writes it via the Affinity
connector only on the user's one-click approval.
"""

from __future__ import annotations

import sqlite3

from ambient.engine import retrieval
from ambient.llm import ollama_client


def draft_note(conn: sqlite3.Connection, entity_name: str,
               meeting_title: str | None, recent_titles: list[str]) -> str:
    # recent_titles are unbounded length — fit() the join to a char budget.
    context = ollama_client.fit(" · ".join(t for t in recent_titles[:8] if t), 1200)
    if ollama_client.available():
        # Ground the note in how the user actually writes (voice corpus) — tone only.
        voice = retrieval.retrieve(conn, entity_name, limit=3)
        voice_ref = "; ".join(v["text"][:120] for v in voice)
        voice_line = (f" Match this person's voice (samples, for tone only — do not "
                      f"copy): {voice_ref}." if voice_ref else "")
        prompt = (
            f"Write a concise CRM note for a VC's deal record on '{entity_name}'. "
            f"Meeting: {meeting_title or 'n/a'}. On-screen context around it: "
            f"{context or 'n/a'}. 3-5 terse factual bullets of likely discussion "
            f"points, then a 'Next steps:' line. No preamble.{voice_line}")
        # This is a cheap, fast PREVIEW in the catch — the Claude-quality final draft is
        # produced by interactive Claude via /twin-inbox. So small tier (7B, resident,
        # ~secs), not the 14B big tier (~147s cold-load on 18GB — impractical to fire
        # routinely). Big tier stays available for rare async tasks (see ollama_client.reason).
        out = ollama_client.reason(prompt, tier="small", num_predict=220)
        if out and out.strip():
            return out.strip()
    head = f"{entity_name}" + (f" — {meeting_title}" if meeting_title else "")
    return f"{head}\nContext: {context or '(none captured)'}\nNext steps: (add)"
