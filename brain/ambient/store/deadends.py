"""Dead-ends — the negative-knowledge log (LAW 5): what was already TRIED and WHY it failed.

Everyone keeps positive rules ("do X"); almost nobody keeps a durable record of the approaches that DIDN'T
work and why — so a fresh subagent (or a post-compaction context) cheerfully re-attempts a known dead end.
This is that record, keyed so it can be recalled for the CURRENT task before an approach is chosen.

Redline honored: `why_failed` is REQUIRED and NON-EMPTY — a dead-end without the reason is noise that would
wrongly block a valid retry. `fundamental` marks "don't retry this shape at all" vs an incidental failure
(bad param, transient) that a different attempt could still get past. Model-free store. Populate from
keel/cub `refuted`/`grounded_fail` verdicts, a per-run CHANGELOG harvest, or `record_dead_end` directly.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from typing import Any

from ambient.llm import ollama_client

_ENSURE = """
CREATE TABLE IF NOT EXISTS dead_ends (
    id             INTEGER PRIMARY KEY,
    ts             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    task_signature TEXT NOT NULL,           -- what was being attempted (free text; matched for recall)
    approach       TEXT NOT NULL,           -- the approach that failed
    why_failed     TEXT NOT NULL,           -- WHY (fundamental vs incidental) — REQUIRED, never empty
    fundamental    INTEGER NOT NULL DEFAULT 0, -- 1 = don't retry this shape; 0 = incidental, a variant might pass
    source         TEXT,                    -- keel | cub | changelog | manual
    embedding      TEXT,                    -- JSON vector of (task_signature + approach) for semantic recall
    schema_v       INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_dead_ends_ts ON dead_ends(ts);
"""

_STOP = {"the", "a", "an", "to", "of", "and", "or", "for", "in", "on", "with", "is", "it", "this", "that",
         "be", "by", "as", "at", "from", "into", "via", "using", "use", "add", "make"}
_SEM_THRESHOLD = 0.55   # cosine floor for a semantic hit (nomic-embed-scale); below this = not relevant
_MIN_OVERLAP = 2        # token pass needs ≥2 shared distinctive tokens — one common word isn't relevance


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(dead_ends)").fetchall()}
    if "embedding" not in cols:                       # migrate a pre-embedding table (added 2026-07-14)
        conn.execute("ALTER TABLE dead_ends ADD COLUMN embedding TEXT")
    if "source_ref" not in cols:                      # dedup key for auto-derived dead-ends (idempotent scans)
        conn.execute("ALTER TABLE dead_ends ADD COLUMN source_ref TEXT")
    # unique only among rows that HAVE a source_ref, so manual records (NULL) never collide
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_dead_ends_srcref "
                 "ON dead_ends(source_ref) WHERE source_ref IS NOT NULL")


def _tokens(text: str | None) -> set[str]:
    return {w for w in re.sub(r"[^a-z0-9 ]", " ", (text or "").lower()).split()
            if len(w) > 2 and w not in _STOP}


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _embed(text: str) -> list[float] | None:
    """Embed text via Ollama; None if unavailable (recall degrades to token-overlap). Never raises."""
    try:
        if not ollama_client.available():
            return None
        v = ollama_client.embed(text)
        return list(v) if v else None
    except Exception:
        return None


def record(conn: sqlite3.Connection, d: dict[str, Any]) -> int:
    """Record a failed approach. Raises ValueError if why_failed is missing/blank (the redline). Stores a
    semantic embedding of (task_signature + approach) when Ollama is available, so a PARAPHRASE of the same
    failure still recalls it (str-coerced so a non-str input raises ValueError, not AttributeError)."""
    ensure(conn)
    for k in ("task_signature", "approach", "why_failed"):   # a non-str is a caller bug → ValueError, not a crash
        if d.get(k) is not None and not isinstance(d.get(k), str):
            raise ValueError(f"{k} must be a string, got {type(d.get(k)).__name__}")
    why = (d.get("why_failed") or "").strip()
    if not why:
        raise ValueError("a dead-end MUST record why_failed — a reasonless dead-end is noise that wrongly blocks retries")
    task = (d.get("task_signature") or "").strip()
    approach = (d.get("approach") or "").strip()
    if not task or not approach:
        raise ValueError("task_signature and approach are required")
    src_ref = d.get("source_ref")
    if src_ref:                                       # dedup: an identical (task,approach) is a no-op, not a dup
        row = conn.execute("SELECT id FROM dead_ends WHERE source_ref=?", (src_ref,)).fetchone()
        if row:
            return row[0]
    vec = _embed(f"{task} — {approach}")
    cur = conn.execute(
        "INSERT INTO dead_ends (task_signature, approach, why_failed, fundamental, source, embedding, source_ref) "
        "VALUES (?,?,?,?,?,?,?)",
        (task, approach, why, int(d.get("fundamental", 0)), d.get("source", "manual"),
         json.dumps(vec) if vec else None, src_ref))
    conn.commit()
    return cur.lastrowid


def relevant(conn: sqlite3.Connection, task: str, limit: int = 8,
             semantic: bool = True) -> list[dict[str, Any]]:
    """Failed approaches relevant to the CURRENT task. SEMANTIC first (cosine ≥ threshold over stored
    embeddings — so a paraphrase of the same failure still surfaces), then token-overlap as a supplement
    and as the graceful fallback when Ollama is down (mirrors retrieval.py). Fundamental dead-ends boosted.

    `semantic=False` skips the Ollama embed entirely (pure token-overlap) — REQUIRED for the per-prompt
    inject hook, where a live embed call (worst case: a cold model reload during the typing gap) would tax
    every prompt. The MCP tool / explicit CLI keep semantic on (agent-initiated, latency-tolerant)."""
    ensure(conn)
    rows = [dict(r) for r in conn.execute("SELECT * FROM dead_ends LIMIT 2000").fetchall()]
    if not rows:
        return []

    ranked: list[tuple[float, dict]] = []
    seen: set[int] = set()

    qvec = _embed(task) if semantic else None
    if qvec:                                          # semantic pass (high quality)
        for d in rows:
            if not d.get("embedding"):
                continue
            try:
                sim = _cosine(qvec, json.loads(d["embedding"]))
            except Exception:
                continue
            if sim >= _SEM_THRESHOLD:
                ranked.append((100 + sim + (0.5 if d["fundamental"] else 0), d))
                seen.add(d["id"])

    q = _tokens(task)                                 # token pass (supplement + fallback when Ollama down)
    if q:
        for d in rows:
            if d["id"] in seen:
                continue
            overlap = len(q & (_tokens(d["task_signature"]) | _tokens(d["approach"])))
            if overlap >= _MIN_OVERLAP:               # ≥2 distinctive tokens — a single shared common word
                ranked.append((overlap + (0.5 if d["fundamental"] else 0), d))  # ("model"/"test") is NOT relevance
                seen.add(d["id"])

    ranked.sort(key=lambda p: -p[0])
    return [d for _, d in ranked[:limit]]


def recent(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    ensure(conn)
    return [dict(r) for r in conn.execute(
        "SELECT * FROM dead_ends ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()]


def from_episodes(conn: sqlite3.Connection) -> int:
    """Auto-derive dead-ends from drive_episodes the user ABANDONED (action_class rebuild/pivot) — an approach he
    scrapped IS a dead end, and it's already extracted, so the store fills itself instead of by hand. Idempotent
    (deduped on the episode via source_ref). Returns the count newly added. No embedding here (kept fast for the
    inject hook); recall falls back to token-overlap for these until a later embed pass adds vectors."""
    ensure(conn)
    added = 0
    for r in conn.execute(
            "SELECT ts, situation, prior_action, user_action, principle FROM drive_episodes "
            "WHERE action_class IN ('rebuild','pivot')").fetchall():
        d = dict(r)
        approach = (d.get("prior_action") or "").strip()
        # prior_action holds the assistant's prior TURN. Only a CRISP one is a usable "approach"; a long
        # status/debrief dump is noise, not a dead-end. Quality-gate on length, then keep the first sentence.
        if not (8 <= len(approach) <= 220):
            continue
        approach = approach.split(". ")[0][:140].strip()
        why = (d.get("principle") or d.get("user_action") or "").strip()[:200]
        task = (d.get("situation") or "").strip()[:140]
        if not (why and approach and task):
            continue
        cur = conn.execute(
            "INSERT INTO dead_ends (task_signature, approach, why_failed, fundamental, source, source_ref) "
            "VALUES (?,?,?,1,'drive-episode',?) ON CONFLICT DO NOTHING",
            (task, approach, why, f"ep:{d['ts']}"))
        added += cur.rowcount
    conn.commit()
    return added
