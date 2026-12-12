"""Semantic layer — nomic embeddings replace crude keyword overlap where a corpus is populated.

Reuses the existing embedding infra (`ollama_client.embed`, sqlite-vec vec tables) + numpy for
cosine. Everything is GATED on `ollama_client.available()`: when ollama is down (or in tests), the
callers fall back to the existing keyword/token paths — so this is a NON-BREAKING quality upgrade.

Judgment embeddings are cached in `vec_judgments` by a separate populate job (`embed_judgments_pending`),
so the read paths (`similar_judgments`, `theme_clusters`) stay READ-ONLY.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import numpy as np

from ambient.config import EMBED_DIM
from ambient.engine import embed as _embed_engine  # _serialize
from ambient.llm import ollama_client


def available() -> bool:
    return ollama_client.available()


def embed(text: str) -> list[float] | None:
    v = ollama_client.embed(text or "")
    return v if v and len(v) == EMBED_DIM else None


def cosine_topk(query_vec: list[float], items: list[tuple[Any, list[float]]],
                k: int = 8) -> list[tuple[Any, float]]:
    """items = [(obj, vec)]. Return [(obj, cosine)] top-k, descending. Pure numpy — no I/O."""
    if not query_vec or not items:
        return []
    q = np.asarray(query_vec, dtype=float)
    qn = np.linalg.norm(q)
    if qn == 0:
        return []
    scored = []
    for obj, v in items:
        if not v:
            continue
        a = np.asarray(v, dtype=float)
        an = np.linalg.norm(a)
        if an:
            scored.append((obj, float(q @ a / (qn * an))))
    scored.sort(key=lambda x: -x[1])
    return scored[:k]


def _vec_ready(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS vec_judgments "
                     f"USING vec0(embedding float[{EMBED_DIM}])")
        return True
    except sqlite3.OperationalError:
        return False  # sqlite-vec extension not loaded


def embed_judgments_pending(conn: sqlite3.Connection, limit: int = 500) -> int:
    """Embed judgment steers into vec_judgments (the cache the read paths use). No-op if ollama or
    sqlite-vec is unavailable. Safe to run repeatedly (only embeds rows not yet cached)."""
    if not available() or not _vec_ready(conn):
        return 0
    from ambient.store import judgments
    have = {r[0] for r in conn.execute("SELECT rowid FROM vec_judgments").fetchall()}
    n = 0
    for r in judgments.list(conn, limit=limit):
        if r["id"] in have:
            continue
        v = embed(r.get("steer", ""))
        if v:
            conn.execute("INSERT OR REPLACE INTO vec_judgments(rowid, embedding) VALUES (?, ?)",
                         (r["id"], _embed_engine._serialize(v)))
            n += 1
    conn.commit()
    return n


def _cached_vecs(conn: sqlite3.Connection) -> dict[int, list[float]]:
    if not _has_vec_table(conn):
        return {}
    out = {}
    for r in conn.execute("SELECT rowid, embedding FROM vec_judgments").fetchall():
        try:
            out[r[0]] = list(np.frombuffer(r[1], dtype=np.float32))
        except (TypeError, ValueError):
            pass
    return out


def _has_vec_table(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'vec_judgments'").fetchone() is not None


def similar_judgments(conn: sqlite3.Connection, query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Judgment rows semantically most similar to `query` (READ-ONLY over the cached vec_judgments).
    Empty when ollama is down / nothing cached — the caller then falls back to keyword overlap."""
    if not available():
        return []
    qv = embed(query)
    if not qv:
        return []
    cached = _cached_vecs(conn)
    if not cached:
        return []
    from ambient.store import judgments
    by_id = {r["id"]: r for r in judgments.list(conn, limit=1000)}
    items = [(by_id[jid], vec) for jid, vec in cached.items() if jid in by_id]
    return [dict(obj, _score=round(score, 4)) for obj, score in cosine_topk(qv, items, limit)]


# --- drive_episodes corpus (Next-Drive): same vec pattern as judgments ---------------------

def _vec_episodes_ready(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS vec_drive_episodes "
                     f"USING vec0(embedding float[{EMBED_DIM}])")
        return True
    except sqlite3.OperationalError:
        return False


def embed_episodes_pending(conn: sqlite3.Connection, limit: int = 20000) -> int:
    """Embed each episode's SITUATION side into vec_drive_episodes (retrieval cache). No-op if ollama or
    sqlite-vec unavailable; only embeds episodes not yet cached (safe to run repeatedly)."""
    if not available() or not _vec_episodes_ready(conn):
        return 0
    from ambient.store import episodes
    have = {r[0] for r in conn.execute("SELECT rowid FROM vec_drive_episodes").fetchall()}
    n = 0
    for r in episodes.all_episodes(conn, limit=limit):
        if r["id"] in have:
            continue
        v = embed(episodes.embed_text(r))
        if v:
            conn.execute("INSERT OR REPLACE INTO vec_drive_episodes(rowid, embedding) VALUES (?, ?)",
                         (r["id"], _embed_engine._serialize(v)))
            n += 1
    conn.commit()
    return n


def episode_vecs(conn: sqlite3.Connection) -> dict[int, list[float]]:
    """Cached episode embeddings {episode_id: vec} — public so the offline eval can build its own
    group-split retrieval (train-only) without leakage. Empty if nothing cached."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'vec_drive_episodes'").fetchone() is None:
        return {}
    out: dict[int, list[float]] = {}
    for r in conn.execute("SELECT rowid, embedding FROM vec_drive_episodes").fetchall():
        try:
            out[r[0]] = list(np.frombuffer(r[1], dtype=np.float32))
        except (TypeError, ValueError):
            pass
    return out


def similar_episodes(conn: sqlite3.Connection, query: str, limit: int = 8,
                     exclude_sessions: set[str] | None = None) -> list[dict[str, Any]]:
    """Episodes whose SITUATION is most similar to `query` (READ-ONLY, live retrieval). `exclude_sessions`
    drops those sessions (the eval's leakage guard). Empty when ollama down / nothing cached."""
    if not available():
        return []
    qv = embed(query)
    if not qv:
        return []
    cached = episode_vecs(conn)
    if not cached:
        return []
    from ambient.store import episodes
    by_id = {r["id"]: r for r in episodes.all_episodes(conn)}
    excl = exclude_sessions or set()
    items = [(by_id[eid], vec) for eid, vec in cached.items()
             if eid in by_id and by_id[eid].get("session_id") not in excl]
    return [dict(obj, _score=round(score, 4)) for obj, score in cosine_topk(qv, items, limit)]


def theme_clusters(conn: sqlite3.Connection, kind: str | None = None,
                   n_clusters: int = 6) -> list[dict[str, Any]]:
    """Semantic theme clusters of judgment steers (real themes, not token frequency). READ-ONLY over
    cached embeddings. Empty when ollama down / too few cached — caller falls back to token themes."""
    if not available():
        return []
    cached = _cached_vecs(conn)
    if len(cached) < max(4, n_clusters):
        return []
    from ambient.store import judgments
    rows = {r["id"]: r for r in judgments.list(conn, limit=1000)
            if kind is None or r.get("kind") == kind}
    ids = [i for i in cached if i in rows]
    if len(ids) < max(4, n_clusters):
        return []
    X = np.asarray([cached[i] for i in ids], dtype=float)
    from sklearn.cluster import AgglomerativeClustering
    k = min(n_clusters, len(ids))
    labels = AgglomerativeClustering(n_clusters=k).fit_predict(X)
    out = []
    for c in range(k):
        members = [ids[j] for j in range(len(ids)) if labels[j] == c]
        if not members:
            continue
        centroid = X[[j for j in range(len(ids)) if labels[j] == c]].mean(axis=0)
        # representative = member closest to the cluster centroid
        best = max(members, key=lambda i: float(np.dot(cached[i], centroid)))
        out.append({"count": len(members), "example": (rows[best].get("steer") or "")[:120],
                    "members": members})
    out.sort(key=lambda t: -t["count"])
    return out
