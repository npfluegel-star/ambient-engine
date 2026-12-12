"""Auto-proposed goal inbox (Autonomous Loop, Phase 2) — the alignment gate for self-generated work.

The loop's primary work is front-loaded braces the user states. This inbox is the SECOND source: the brain mines candidate
goals from measured signals (automatable friction, under-executed ceiling moves, recurring rule-violations) and parks
them here for the user to APPROVE. Approval is the alignment control — an auto-generated goal cannot enter the autonomous
loop until a human greenlights it, and that greenlight requires the AUTHORITY TOKEN (default-deny: a future autonomous
flow must not be able to self-approve its own proposed goals and run unbounded). Reject/approve are recorded so the
proposer doesn't re-surface a settled idea.

Model-free. One row per candidate, deduped on `source_ref`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ambient import authority

SOURCES = ("friction", "ceiling", "violation", "manual", "ambient_fallback")
STATUSES = ("pending", "approved", "rejected")

_ENSURE = """
CREATE TABLE IF NOT EXISTS goal_inbox (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,
    source_ref  TEXT NOT NULL UNIQUE,          -- dedup key; a settled idea is never re-proposed
    title       TEXT NOT NULL,
    detail      TEXT,
    score       REAL NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'pending',
    note        TEXT,
    run_id      TEXT,                           -- set when an approved goal is promoted to a brace/run
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    decided_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_goal_inbox_status ON goal_inbox(status, score);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def propose(conn: sqlite3.Connection, source: str, source_ref: str, title: str,
            detail: str | None = None, score: float = 0.0) -> int | None:
    """Deposit a candidate goal. Deduped on source_ref: a NEW ref is inserted (pending); an existing PENDING ref has
    its score/title refreshed; an already-DECIDED ref (approved/rejected) is left untouched (don't re-surface a
    settled idea). Returns the row id, or None if it was suppressed as already-decided."""
    ensure(conn)
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}")
    if not (source_ref or "").strip() or not (title or "").strip():
        raise ValueError("source_ref and title are required")
    # NORMALIZE the dedup key: collapse whitespace + lowercase so a re-cased / re-spaced free-text ref (e.g. a
    # reworded ceiling 'frontier_move') maps to the SAME row and can't resurface a settled nag (critic queue-hygiene).
    source_ref = " ".join(str(source_ref).split()).lower()
    row = conn.execute("SELECT id, status FROM goal_inbox WHERE source_ref=?", (source_ref,)).fetchone()
    if row is not None:
        if row[1] != "pending":
            return None                                       # settled — leave it
        conn.execute("UPDATE goal_inbox SET title=?, detail=?, score=? WHERE id=?",
                     (title, detail, float(score), row[0]))
        conn.commit()
        return row[0]
    cur = conn.execute(
        "INSERT INTO goal_inbox (source, source_ref, title, detail, score) VALUES (?,?,?,?,?)",
        (source, source_ref, title, detail, float(score)))
    conn.commit()
    return cur.lastrowid


def pending(conn: sqlite3.Connection, top: int = 20) -> list[dict[str, Any]]:
    ensure(conn)
    rows = conn.execute(
        "SELECT id, source, source_ref, title, detail, score, status FROM goal_inbox "
        "WHERE status='pending' ORDER BY score DESC, id LIMIT ?", (top,)).fetchall()
    return [{"id": r[0], "source": r[1], "source_ref": r[2], "title": r[3], "detail": r[4],
             "score": r[5], "status": r[6]} for r in rows]


def approved_unpromoted(conn: sqlite3.Connection, top: int = 50) -> list[dict[str, Any]]:
    """Approved goals not yet promoted to a run (run_id IS NULL) — this is what a driver/Phase-4 burst reads to find
    RUNNABLE approved work: the goal has cleared the human alignment gate (approve(), authority-token-required) but
    hasn't yet been turned into a brace/run (mark_promoted() hasn't fired for it). Score-ordered, same shape and
    `top`-cap convention as pending(), so a promoted goal drops out of this list without needing a status change."""
    ensure(conn)
    rows = conn.execute(
        "SELECT id, source, source_ref, title, detail, score, status FROM goal_inbox "
        "WHERE status='approved' AND run_id IS NULL ORDER BY score DESC, id LIMIT ?", (top,)).fetchall()
    return [{"id": r[0], "source": r[1], "source_ref": r[2], "title": r[3], "detail": r[4],
             "score": r[5], "status": r[6]} for r in rows]


def get(conn: sqlite3.Connection, goal_id: int) -> dict | None:
    ensure(conn)
    r = conn.execute("SELECT id, source, source_ref, title, detail, score, status, run_id "
                     "FROM goal_inbox WHERE id=?", (goal_id,)).fetchone()
    if not r:
        return None
    return {"id": r[0], "source": r[1], "source_ref": r[2], "title": r[3], "detail": r[4],
            "score": r[5], "status": r[6], "run_id": r[7]}


def approve(conn: sqlite3.Connection, goal_id: int, authority_token: str) -> dict:
    """PRIVILEGED: greenlight an auto-proposed goal to enter the loop. Requires the authority token — an asserted
    approval is not enough, so an autonomous/injected flow cannot self-approve its own proposed goals. Returns the
    approved goal (the driver then front-loads it as a brace via start_run)."""
    authority.require(authority_token, f"approve_goal:{goal_id}")
    ensure(conn)
    g = get(conn, goal_id)
    if g is None:
        raise ValueError(f"no goal {goal_id}")
    if g["status"] != "pending":
        raise ValueError(f"goal {goal_id} is already {g['status']}")
    conn.execute("UPDATE goal_inbox SET status='approved', decided_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                 "WHERE id=?", (goal_id,))
    conn.commit()
    return {**g, "status": "approved"}


def reject(conn: sqlite3.Connection, goal_id: int, note: str | None = None) -> None:
    """Decline a proposed goal (a normal review action — no token needed to say NO). It won't be re-surfaced."""
    ensure(conn)
    conn.execute("UPDATE goal_inbox SET status='rejected', note=?, "
                 "decided_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?", (note, goal_id))
    conn.commit()


def mark_promoted(conn: sqlite3.Connection, goal_id: int, run_id: str) -> None:
    """Link an approved goal to the run_id it became — closes the loop from proposal to execution."""
    ensure(conn)
    conn.execute("UPDATE goal_inbox SET run_id=? WHERE id=?", (run_id, goal_id))
    conn.commit()
