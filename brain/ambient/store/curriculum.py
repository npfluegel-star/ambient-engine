"""POET curriculum store (Deeper Dream, Pillar 1) — a coevolving population of challenges + their best solutions.

POET keeps an OPEN-ENDED curriculum: a population of challenges (tasks/environments), each paired with the best
solution found so far. A challenge earns a place only while it is in the GOLDILOCKS band — solvable by the current
system but not trivially (Minimal Criterion Coevolution). As capability rises, a once-hard challenge becomes
too-easy and GRADUATES (retires), which is the signal to generate harder ones — the curriculum escalates itself.

This store holds the population + lineage (parent_id) + each challenge's best verified solution and its status.
The goldilocks/graduation LOGIC lives in engine.poet; this is the durable record. Model-free. Append + update.
"""

from __future__ import annotations

import sqlite3

STATUSES = ("active", "too_easy", "unsolved", "graduated")

_ENSURE = """
CREATE TABLE IF NOT EXISTS curriculum_challenges (
    id            INTEGER PRIMARY KEY,
    challenge     TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',   -- active | too_easy | unsolved | graduated
    solve_score   REAL,                             -- latest grounded solve-rate (0..1); NULL until evaluated
    best_solution TEXT,
    best_score    REAL,
    parent_id     INTEGER,                          -- lineage: the challenge this was mutated from
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS ix_curric_status ON curriculum_challenges(status);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def add(conn: sqlite3.Connection, challenge: str, status: str, solve_score: float | None,
        parent_id: int | None = None) -> int:
    ensure(conn)
    if not (challenge or "").strip():
        raise ValueError("challenge is required")
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    cur = conn.execute(
        "INSERT INTO curriculum_challenges (challenge, status, solve_score, parent_id) VALUES (?,?,?,?)",
        (challenge.strip(), status, solve_score, parent_id))
    return cur.lastrowid


def get(conn: sqlite3.Connection, challenge_id: int) -> dict | None:
    ensure(conn)
    r = conn.execute(
        "SELECT id, challenge, status, solve_score, best_solution, best_score, parent_id, created_at, updated_at "
        "FROM curriculum_challenges WHERE id=?", (challenge_id,)).fetchone()
    if not r:
        return None
    return {"id": r[0], "challenge": r[1], "status": r[2], "solve_score": r[3], "best_solution": r[4],
            "best_score": r[5], "parent_id": r[6], "created_at": r[7], "updated_at": r[8]}


def set_status(conn: sqlite3.Connection, challenge_id: int, status: str, solve_score: float | None = None) -> None:
    ensure(conn)
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}")
    if solve_score is None:
        conn.execute("UPDATE curriculum_challenges SET status=?, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                     "WHERE id=?", (status, challenge_id))
    else:
        conn.execute("UPDATE curriculum_challenges SET status=?, solve_score=?, "
                     "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
                     (status, float(solve_score), challenge_id))


def update_best(conn: sqlite3.Connection, challenge_id: int, solution: str, score: float) -> bool:
    """Record a solution as the challenge's best iff it's strictly better. Returns whether it replaced the best."""
    ensure(conn)
    row = conn.execute("SELECT best_score FROM curriculum_challenges WHERE id=?", (challenge_id,)).fetchone()
    if row is None:
        raise ValueError(f"no challenge #{challenge_id}")
    if row[0] is not None and float(score) <= row[0]:
        return False
    conn.execute("UPDATE curriculum_challenges SET best_solution=?, best_score=?, "
                 "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
                 (solution, float(score), challenge_id))
    return True


def by_status(conn: sqlite3.Connection, status: str) -> list[dict]:
    ensure(conn)
    rows = conn.execute("SELECT id FROM curriculum_challenges WHERE status=? ORDER BY id", (status,)).fetchall()
    return [get(conn, r[0]) for r in rows]
