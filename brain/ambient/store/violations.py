"""Violation candidates — principles the user keeps having to enforce by hand (LAW 6).

The friction-observer's twin: friction that recurs → a tool; a *rule-violation* that recurs → a HOOK. When
the user keeps having to intervene (redline/rebuild/pivot/correct) on the SAME principle, the soft nudge isn't
holding — that principle is a candidate for promotion to a HARNESS-ENFORCED hook (the one rung the model
can't ignore under context pressure). Only a MECHANIZABLE principle (one a deterministic hook can actually
check) can be promoted; the rest are surfaced as "recurring, needs a human rule". (We deliberately do NOT
gate on the redline `flagged` field — that's the gate's true-positive predicate, not a failure signal.)

Model-free store, deduped on `principle_id`; a re-scan refreshes count/score/example without losing the
verdict. Mirrors store/friction.py exactly: the user's verdict (promote | no) is the human oracle, his
promote-rate IS the precision signal. A `promote` routes to /plan for a SUPERVISED hook build — nothing
auto-generates or auto-wires a hook. See [[standard-bundle]] LAW 6.
"""

from __future__ import annotations

import sqlite3
from typing import Any

VERDICTS = ("promote", "no")

_ENSURE = """
CREATE TABLE IF NOT EXISTS violation_candidates (
    id            INTEGER PRIMARY KEY,
    ts            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    principle_id  TEXT NOT NULL UNIQUE,      -- canonical key: a feedback-* slug, or normalized principle text
    principle_text TEXT NOT NULL,            -- human-readable principle
    count         INTEGER NOT NULL DEFAULT 0,-- times the user had to intervene (redline/rebuild/pivot/correct) on it
    score         REAL NOT NULL DEFAULT 0,   -- rank key: count × (mechanizable ? 2 : 1)
    mechanizable  INTEGER NOT NULL DEFAULT 0,-- can a DETERMINISTIC hook enforce it? only these can be promoted
    hook_kind     TEXT,                      -- the suggested hook (for a mechanizable candidate)
    example       TEXT,                      -- a concrete instance (the turn the user had to intervene)
    verdict       TEXT,                      -- promote | no  (the user's oracle; NULL = un-reviewed)
    note          TEXT,
    verdict_at    TEXT,
    schema_v      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_violation_verdict ON violation_candidates(verdict);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def upsert(conn: sqlite3.Connection, c: dict[str, Any]) -> None:
    """Insert a detected candidate, or refresh its count/score/example on re-scan (verdict preserved)."""
    ensure(conn)
    conn.execute(
        "INSERT INTO violation_candidates (principle_id, principle_text, count, score, mechanizable, "
        "hook_kind, example) VALUES (:principle_id,:principle_text,:count,:score,:mechanizable,:hook_kind,"
        ":example) "
        "ON CONFLICT(principle_id) DO UPDATE SET count=excluded.count, score=excluded.score, "
        "mechanizable=excluded.mechanizable, hook_kind=excluded.hook_kind, example=excluded.example, "
        "principle_text=excluded.principle_text",
        {"principle_id": c["principle_id"], "principle_text": c["principle_text"],
         "count": c.get("count", 0), "score": c.get("score", 0.0),
         "mechanizable": int(c.get("mechanizable", 0)), "hook_kind": c.get("hook_kind"),
         "example": c.get("example")})


def record_verdict(conn: sqlite3.Connection, principle_id: str, verdict: str,
                   note: str | None = None) -> bool:
    """The user's verdict: 'promote' (→ route to /plan for a supervised hook build) or 'no'. The human oracle."""
    ensure(conn)
    v = (verdict or "").strip().lower()
    if v not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")
    cur = conn.execute(
        "UPDATE violation_candidates SET verdict=?, note=?, "
        "verdict_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE principle_id=?", (v, note, principle_id))
    conn.commit()
    return cur.rowcount > 0


def list_open(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    """Un-reviewed candidates, highest score first (mechanizable + most-recurring lead) — the /violations queue."""
    ensure(conn)
    return [dict(r) for r in conn.execute(
        "SELECT * FROM violation_candidates WHERE verdict IS NULL ORDER BY score DESC LIMIT ?",
        (limit,)).fetchall()]


def list_graded(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure(conn)
    return [dict(r) for r in conn.execute(
        "SELECT * FROM violation_candidates WHERE verdict IS NOT NULL ORDER BY verdict_at DESC").fetchall()]


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure(conn)
    total = conn.execute("SELECT COUNT(*) c FROM violation_candidates").fetchone()["c"]
    by_v = {r["verdict"] or "open": r["c"] for r in conn.execute(
        "SELECT verdict, COUNT(*) c FROM violation_candidates GROUP BY verdict").fetchall()}
    graded = by_v.get("promote", 0) + by_v.get("no", 0)
    promote = by_v.get("promote", 0)
    return {"total": total, "by_verdict": by_v,
            "promote_rate": round(promote / graded, 3) if graded else None}
