"""Retrieval over your 'voice' corpus + prompt history — the "model picks which the user
reference points to use per request" layer.

HYBRID + COMPRESS (folded from edge-llm-kit): overfetch ~30 candidates from BOTH bm25
(voice_fts) and semantic KNN (nomic vectors over vec_voice), then fuse the two rankings
with Reciprocal Rank Fusion and return the best `limit`. Read-only, fail-safe: if Ollama /
sqlite-vec is unavailable the vector side returns nothing and it degrades to pure bm25 —
exactly the previous behavior, so nothing regresses when the model is down.
"""

from __future__ import annotations

import re
import sqlite3

_OVERFETCH = 30   # pull a wide pool from each retriever, then compress via RRF
_RRF_K = 60       # standard Reciprocal Rank Fusion damping constant


def _fts_query(text: str) -> str | None:
    toks = re.findall(r"[A-Za-z0-9_]{3,}", text or "")
    return " OR ".join(f'"{t}"' for t in toks[:12]) if toks else None


def _rrf(rankings: list[list[str]], k: int = _RRF_K) -> list[str]:
    """Reciprocal Rank Fusion: fuse several best-first key rankings into one. A key that
    ranks high in MULTIPLE retrievers wins. Pure Python — no deps, no model."""
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return sorted(scores, key=lambda key: -scores[key])


def retrieve(conn: sqlite3.Connection, query: str, limit: int = 6) -> list[dict]:
    """Your most relevant reference points for a query — fused bm25 + semantic over the
    voice corpus (git/shell/docs/messages/browser), plus your effective Claude Code prompts."""
    m = _fts_query(query)
    if not m:
        return []

    items: dict[str, dict] = {}   # text -> {source, text}
    bm25_keys: list[str] = []
    try:
        for r in conn.execute(
            "SELECT v.source, v.text FROM voice_fts f JOIN voice v ON v.id = f.rowid "
            "WHERE voice_fts MATCH ? ORDER BY bm25(voice_fts) LIMIT ?",
            (m, _OVERFETCH)).fetchall():
            items.setdefault(r["text"], {"source": r["source"], "text": r["text"]})
            bm25_keys.append(r["text"])
    except sqlite3.OperationalError:
        pass

    # Semantic side (fail-safe: [] when Ollama/vec down → fusion is just bm25).
    vec_keys: list[str] = []
    try:
        from ambient.engine import embed
        for r in embed.voice_knn(conn, query, k=_OVERFETCH):
            items.setdefault(r["text"], {"source": r["source"], "text": r["text"]})
            vec_keys.append(r["text"])
    except Exception:  # noqa: BLE001 — retrieval must never crash a recall
        pass

    fused = _rrf([bm25_keys, vec_keys]) if vec_keys else bm25_keys
    out = [items[k] for k in fused][:limit]

    # Effective prompts (bm25 only) — append, then cap, as before.
    try:
        for r in conn.execute(
            "SELECT cp.text FROM code_prompts_fts f JOIN code_prompts cp ON cp.id = f.rowid "
            "WHERE code_prompts_fts MATCH ? AND cp.edits_after >= 1 "
            "ORDER BY bm25(code_prompts_fts) LIMIT ?", (m, max(2, limit // 2))).fetchall():
            out.append({"source": "prompt", "text": r["text"]})
    except sqlite3.OperationalError:
        pass
    return out[:limit]
