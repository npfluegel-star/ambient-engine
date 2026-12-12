"""Friction candidates — repeated automatable frictions the observer detected in the user's build work.

The first organ of the summit's OPPORTUNITY DETECTOR, at the lowest autonomy rung (notice + ask). The
detector (engine/friction.py) mines his transcripts for repeated automatable patterns and upserts them
here; the user's verdict (want_it | no) is the human oracle — his yes-rate IS the precision signal, exactly
like the redline gate. Nothing auto-builds; a 'want_it' routes to /plan for a supervised build.

Model-free store. A candidate is deduped on `signature` (kind + the pattern); a re-scan refreshes its
count/est without losing the verdict. Mirrors store/styles.py (proposed → graded).
"""

from __future__ import annotations

import sqlite3
from typing import Any

VERDICTS = ("want_it", "no")

_ENSURE = """
CREATE TABLE IF NOT EXISTS friction_candidates (
    id            INTEGER PRIMARY KEY,
    ts            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    signature     TEXT NOT NULL UNIQUE,      -- dedup key: kind + normalized pattern
    kind          TEXT NOT NULL,             -- command_seq | prompt_intent
    pattern_text  TEXT NOT NULL,             -- human-readable pattern (e.g. "source -> source -> source")
    count         INTEGER NOT NULL DEFAULT 0,
    score         REAL NOT NULL DEFAULT 0,   -- honest rank key: count × automatability (the sort order)
    est_minutes   REAL NOT NULL DEFAULT 0,   -- ROUGH heuristic estimate (arbitrary per-instance seconds), a hint only
    example       TEXT,                      -- a concrete instance
    suggested_fix TEXT,                      -- what the tool would be
    verdict       TEXT,                      -- want_it | no  (the user's oracle; NULL = un-reviewed)
    note          TEXT,
    verdict_at    TEXT,
    schema_v      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_friction_verdict ON friction_candidates(verdict);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def upsert(conn: sqlite3.Connection, c: dict[str, Any]) -> None:
    """Insert a detected candidate, or refresh its count/est/example on re-scan (verdict preserved)."""
    ensure(conn)
    conn.execute(
        "INSERT INTO friction_candidates (signature, kind, pattern_text, count, score, est_minutes, "
        "example, suggested_fix) VALUES (:signature,:kind,:pattern_text,:count,:score,:est_minutes,"
        ":example,:suggested_fix) "
        "ON CONFLICT(signature) DO UPDATE SET count=excluded.count, score=excluded.score, "
        "est_minutes=excluded.est_minutes, example=excluded.example, "
        "suggested_fix=excluded.suggested_fix, pattern_text=excluded.pattern_text",
        {"signature": c["signature"], "kind": c["kind"], "pattern_text": c["pattern_text"],
         "count": c.get("count", 0), "score": c.get("score", 0.0),
         "est_minutes": c.get("est_minutes", 0.0),
         "example": c.get("example"), "suggested_fix": c.get("suggested_fix")})


def record_verdict(conn: sqlite3.Connection, signature: str, verdict: str,
                   note: str | None = None) -> bool:
    """The user's verdict on a candidate: 'want_it' (→ route to /plan) or 'no'. The human oracle."""
    ensure(conn)
    v = (verdict or "").strip().lower()
    if v not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")
    cur = conn.execute(
        "UPDATE friction_candidates SET verdict=?, note=?, "
        "verdict_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE signature=?", (v, note, signature))
    conn.commit()
    return cur.rowcount > 0


def prune_unverdicted(conn: sqlite3.Connection, signatures) -> int:
    """Delete UN-VERDICTED candidates by signature; returns how many rows went.

    Why this exists: upsert only ever REFRESHES a signature the scanner still produces, so a candidate
    the ranking rules have since rejected sits in the queue forever at whatever score it last had. When
    the 2026-07-29 ranking repair stopped emitting `cd` adjacency and X->X repeats, 23 such rows still
    held the top of `/friction` — the improved ranking would have been invisible. The user's verdicts are
    DATA: a graded row (want_it/no) is never deleted, only un-reviewed ones."""
    sigs = [s for s in (signatures or []) if s]
    if not sigs:
        return 0
    ensure(conn)
    n = 0
    for i in range(0, len(sigs), 400):                      # chunk: SQLite caps bound variables
        chunk = sigs[i:i + 400]
        cur = conn.execute(
            "DELETE FROM friction_candidates WHERE verdict IS NULL AND signature IN "
            f"({','.join('?' * len(chunk))})", chunk)
        n += cur.rowcount
    return n


def _as_dict(r: sqlite3.Row) -> dict[str, Any]:
    return dict(r)


def list_open(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    """Un-reviewed candidates, highest est_minutes first — the review queue the user sees in /friction."""
    ensure(conn)
    return [_as_dict(r) for r in conn.execute(
        "SELECT * FROM friction_candidates WHERE verdict IS NULL "
        "ORDER BY score DESC LIMIT ?", (limit,)).fetchall()]


def list_graded(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure(conn)
    return [_as_dict(r) for r in conn.execute(
        "SELECT * FROM friction_candidates WHERE verdict IS NOT NULL ORDER BY verdict_at DESC").fetchall()]


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure(conn)
    total = conn.execute("SELECT COUNT(*) c FROM friction_candidates").fetchone()["c"]
    by_v = {r["verdict"] or "open": r["c"] for r in conn.execute(
        "SELECT verdict, COUNT(*) c FROM friction_candidates GROUP BY verdict").fetchall()}
    graded = by_v.get("want_it", 0) + by_v.get("no", 0)
    want = by_v.get("want_it", 0)
    return {"total": total, "by_verdict": by_v,
            "want_rate": round(want / graded, 3) if graded else None}
