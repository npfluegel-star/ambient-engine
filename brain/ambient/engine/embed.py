"""Embedding pass + semantic search (Ollama-gated).

Embeds event text into the sqlite-vec table for KNN semantic search. Entirely
optional: if Ollama or sqlite-vec is unavailable, these are no-ops and the
system falls back to FTS keyword search.
"""

from __future__ import annotations

import sqlite3

from ambient.engine import lowsignal
from ambient.llm import ollama_client


def _serialize(vec: list[float]) -> bytes | None:
    try:
        import sqlite_vec

        return sqlite_vec.serialize_float32(vec)
    except ImportError:
        return None


def _vec_ready(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'vec_events'"
    ).fetchone()
    return row is not None


def _text(row: sqlite3.Row) -> str:
    parts = [row["app_name"], row["window_title"], row["text"]]
    return " — ".join(p for p in parts if p)


def embed_pending(conn: sqlite3.Connection, limit: int = 200) -> int:
    """Embed un-embedded events. Returns count embedded (0 if Ollama/vec absent)."""
    if not _vec_ready(conn) or not ollama_client.available():
        return 0
    rows = conn.execute(
        "SELECT rowid_alias, app, type, app_name, window_title, text FROM events "
        "WHERE embedded = 0 AND (window_title IS NOT NULL OR text IS NOT NULL) "
        "LIMIT ?",
        (limit,),
    ).fetchall()
    done = 0
    for r in rows:
        # Keep low-signal terminal scrollback out of the vector space; mark it
        # embedded so it isn't rescanned. Its title is embedded via focus_switch.
        if lowsignal.is_low_signal_ocr(r["app"], r["type"]):
            conn.execute("UPDATE events SET embedded = 1 WHERE rowid_alias = ?",
                         (r["rowid_alias"],))
            continue
        vec = ollama_client.embed(_text(r))
        blob = _serialize(vec) if vec else None
        if blob is None:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO vec_events(rowid, embedding) VALUES (?, ?)",
            (r["rowid_alias"], blob),
        )
        conn.execute(
            "UPDATE events SET embedded = 1 WHERE rowid_alias = ?", (r["rowid_alias"],)
        )
        done += 1
    return done


def _vec_voice_ready(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'vec_voice'").fetchone() is not None


def embed_voice_pending(conn: sqlite3.Connection, limit: int = 200) -> int:
    """Embed un-embedded voice rows into vec_voice (powers hybrid recall). No-op (0) if
    Ollama/vec absent. Mirrors embed_pending for events."""
    if not _vec_voice_ready(conn) or not ollama_client.available():
        return 0
    try:
        rows = conn.execute(
            "SELECT id, text FROM voice WHERE embedded = 0 AND text IS NOT NULL LIMIT ?",
            (limit,)).fetchall()
    except sqlite3.OperationalError:
        return 0  # `embedded` column not migrated yet
    done = 0
    for r in rows:
        vec = ollama_client.embed(r["text"][:2000])
        blob = _serialize(vec) if vec else None
        if blob is None:
            continue
        # sqlite-vec vec0 tables don't honor INSERT OR REPLACE (it raises a UNIQUE
        # constraint error) — delete-then-insert is the idempotent pattern. Per-row
        # try/except so one bad row can never crash the always-on brain loop.
        try:
            conn.execute("DELETE FROM vec_voice WHERE rowid = ?", (r["id"],))
            conn.execute("INSERT INTO vec_voice(rowid, embedding) VALUES (?, ?)",
                         (r["id"], blob))
            conn.execute("UPDATE voice SET embedded = 1 WHERE id = ?", (r["id"],))
        except sqlite3.OperationalError:
            continue
        done += 1
    return done


def voice_knn(conn: sqlite3.Connection, query: str, k: int = 30) -> list[dict]:
    """Semantic neighbors of `query` from the voice corpus. Empty list if unavailable —
    so the caller (retrieval.retrieve) cleanly falls back to bm25."""
    if not _vec_voice_ready(conn) or not ollama_client.available():
        return []
    vec = ollama_client.embed(query)
    blob = _serialize(vec) if vec else None
    if blob is None:
        return []
    try:
        rows = conn.execute(
            """
            SELECT v.source, v.text, m.distance
            FROM (SELECT rowid, distance FROM vec_voice WHERE embedding MATCH ? AND k = ?) m
            JOIN voice v ON v.id = m.rowid
            ORDER BY m.distance
            """,
            (blob, k)).fetchall()
    except Exception:  # noqa: BLE001
        return []
    return [{"source": r["source"], "text": r["text"]} for r in rows]


def semantic_search(conn: sqlite3.Connection, query: str,
                    k: int = 10) -> list[dict]:
    """KNN search over embedded events. Empty list if unavailable."""
    if not _vec_ready(conn) or not ollama_client.available():
        return []
    vec = ollama_client.embed(query)
    blob = _serialize(vec) if vec else None
    if blob is None:
        return []
    try:
        # vec0 KNN requires a `k = ?` constraint on the vec table itself, so do
        # the search in a subquery and join the events afterwards.
        rows = conn.execute(
            """
            SELECT e.ts AS when_ts, e.app_name, e.window_title, m.distance
            FROM (
                SELECT rowid, distance FROM vec_events
                WHERE embedding MATCH ? AND k = ?
            ) m
            JOIN events e ON e.rowid_alias = m.rowid
            ORDER BY m.distance
            """,
            (blob, k),
        ).fetchall()
    except Exception:  # noqa: BLE001 — vec/cipher driver errors => no hits
        return []
    return [
        {"when": r["when_ts"], "snippet": r["window_title"],
         "app": r["app_name"], "score": round(1.0 / (1.0 + r["distance"]), 4)}
        for r in rows
    ]
