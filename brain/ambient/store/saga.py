"""Compensating-undo registry — the saga half of the reversibility router (Deeper Dream, Pillar 5).

SagaLLM's insight: an agent action becomes safe to run more autonomously when it ships WITH its own undo — a
registered compensating transaction that provably reverses it. This store is that registry: per action-class, the
compensating action and whether that undo has been VERIFIED to actually reverse the effect (a round-trip test:
do → compensate → confirm original state). An unverified compensator is a claim, not a rollback, and earns nothing.

The reversibility engine reads this: a verified compensator promotes an otherwise-approve-every-time effectful
action to the COMPENSABLE tier (human-ON-the-loop / monitor). Crucially it does NOT rescue the HARD-irreversible
core (send / push / wire / deploy — real exposure a retraction can't unsend); that stays approval-before forever,
so a self-registered "compensator" can never bypass the NEVER-list. Model-free. One row per action_class.
"""

from __future__ import annotations

import sqlite3

_ENSURE = """
CREATE TABLE IF NOT EXISTS saga_compensator (
    action_class  TEXT PRIMARY KEY,
    compensator   TEXT NOT NULL,                 -- the reverse action (name / description / callable id)
    verified      INTEGER NOT NULL DEFAULT 0,    -- 1 only after a proven do→compensate→confirm round-trip
    verified_at   TEXT,
    notes         TEXT,
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def register(conn: sqlite3.Connection, action_class: str, compensator: str, notes: str | None = None) -> None:
    """Register (or replace) a compensating undo for an action-class. Registration alone does NOT verify it —
    `verified` starts 0 and earns nothing until a round-trip proves the undo actually reverses the action."""
    ensure(conn)
    if not (action_class or "").strip() or not (compensator or "").strip():
        raise ValueError("action_class and compensator are both required")
    conn.execute(
        "INSERT INTO saga_compensator (action_class, compensator, notes) VALUES (?,?,?) "
        "ON CONFLICT(action_class) DO UPDATE SET compensator=excluded.compensator, notes=excluded.notes, "
        "verified=0, verified_at=NULL, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
        (action_class.strip(), compensator.strip(), notes))


def mark_verified(conn: sqlite3.Connection, action_class: str) -> None:
    """Mark the registered compensator as VERIFIED — call only after an actual do→compensate→confirm round-trip
    demonstrated it restores the original state. This is what unlocks the COMPENSABLE tier."""
    ensure(conn)
    n = conn.execute(
        "UPDATE saga_compensator SET verified=1, verified_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'), "
        "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE action_class=?", (action_class,)).rowcount
    if not n:
        raise ValueError(f"no compensator registered for {action_class!r} — register() before mark_verified()")


def has_verified_compensator(conn: sqlite3.Connection, action_class: str) -> bool:
    """True only if a compensator is registered AND verified — the honest gate the reversibility router reads."""
    ensure(conn)
    row = conn.execute("SELECT verified FROM saga_compensator WHERE action_class=?", (action_class,)).fetchone()
    return bool(row and row[0])


def get(conn: sqlite3.Connection, action_class: str) -> dict | None:
    """The full compensator record for an action-class (or None)."""
    ensure(conn)
    row = conn.execute(
        "SELECT action_class, compensator, verified, verified_at, notes FROM saga_compensator WHERE action_class=?",
        (action_class,)).fetchone()
    if not row:
        return None
    return {"action_class": row[0], "compensator": row[1], "verified": bool(row[2]),
            "verified_at": row[3], "notes": row[4]}
