"""Verifier-rubric store + human-ratified proposals (Deeper Dream, Pillar 1 — GEPA).

The verifier's rubric is a set of criteria (text exemplars of what the user values / rejects) the Standard scores
candidates against. GEPA (engine.gepa) proposes IMPROVED rubrics, but the rubric is part of the frozen judge — so
a proposal is NEVER auto-applied: it lands only when a human RATIFIES it. This store holds (a) the active rubric and
(b) the proposal queue, each proposal carrying the held-out agreement scores that justify it (the eval evidence).

Model-free. The active rubric is a single JSON row; proposals are append-only with an explicit status.
"""

from __future__ import annotations

import json
import sqlite3

STATUSES = ("proposed", "ratified", "rejected")

_ENSURE = """
CREATE TABLE IF NOT EXISTS active_rubric (
    id          INTEGER PRIMARY KEY CHECK (id = 1),      -- singleton
    criteria    TEXT NOT NULL,                           -- JSON list of criterion strings
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    ratified_by TEXT
);
CREATE TABLE IF NOT EXISTS rubric_proposals (
    id            INTEGER PRIMARY KEY,
    ts            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    candidate     TEXT NOT NULL,                         -- JSON list of criterion strings
    current_score REAL NOT NULL,                         -- current rubric's held-out agreement
    candidate_score REAL NOT NULL,                       -- candidate's held-out agreement
    held_out_n    INTEGER NOT NULL,
    status        TEXT NOT NULL DEFAULT 'proposed',
    decided_at    TEXT,
    decided_by    TEXT
);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def get_active(conn: sqlite3.Connection) -> list[str]:
    """The active rubric criteria (empty list if none set yet)."""
    ensure(conn)
    row = conn.execute("SELECT criteria FROM active_rubric WHERE id=1").fetchone()
    return json.loads(row[0]) if row else []


def set_active(conn: sqlite3.Connection, criteria: list[str], ratified_by: str) -> None:
    """Replace the active rubric. INTERNAL to ratification — `ratified_by` is the human who landed it (the judge is
    frozen; this is the only path that changes it)."""
    ensure(conn)
    if not (ratified_by or "").strip():
        raise ValueError("ratified_by is required — a rubric change is a human act")
    conn.execute(
        "INSERT INTO active_rubric (id, criteria, ratified_by) VALUES (1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET criteria=excluded.criteria, ratified_by=excluded.ratified_by, "
        "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
        (json.dumps(list(criteria)), ratified_by.strip()))


def add_proposal(conn: sqlite3.Connection, candidate: list[str], current_score: float,
                 candidate_score: float, held_out_n: int) -> int:
    """Record a rubric proposal + its held-out eval evidence. Returns the proposal id."""
    ensure(conn)
    cur = conn.execute(
        "INSERT INTO rubric_proposals (candidate, current_score, candidate_score, held_out_n) VALUES (?,?,?,?)",
        (json.dumps(list(candidate)), float(current_score), float(candidate_score), int(held_out_n)))
    return cur.lastrowid


def get_proposal(conn: sqlite3.Connection, proposal_id: int) -> dict | None:
    ensure(conn)
    r = conn.execute(
        "SELECT id, ts, candidate, current_score, candidate_score, held_out_n, status, decided_at, decided_by "
        "FROM rubric_proposals WHERE id=?", (proposal_id,)).fetchone()
    if not r:
        return None
    return {"id": r[0], "ts": r[1], "candidate": json.loads(r[2]), "current_score": r[3],
            "candidate_score": r[4], "held_out_n": r[5], "status": r[6], "decided_at": r[7], "decided_by": r[8]}


def pending(conn: sqlite3.Connection) -> list[dict]:
    """Proposals awaiting human ratification, best improvement first."""
    ensure(conn)
    rows = conn.execute(
        "SELECT id FROM rubric_proposals WHERE status='proposed' "
        "ORDER BY (candidate_score - current_score) DESC").fetchall()
    return [get_proposal(conn, r[0]) for r in rows]


def decide(conn: sqlite3.Connection, proposal_id: int, status: str, decided_by: str) -> None:
    """Mark a proposal ratified or rejected (records who + when). Does NOT itself apply the rubric — the engine's
    ratify() calls set_active only on 'ratified'."""
    ensure(conn)
    if status not in ("ratified", "rejected"):
        raise ValueError("status must be 'ratified' or 'rejected'")
    conn.execute(
        "UPDATE rubric_proposals SET status=?, decided_by=?, decided_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
        "WHERE id=?", (status, decided_by, proposal_id))
