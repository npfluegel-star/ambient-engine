"""Flower kill switch (The Flower, F0) — one action closes every petal and stops all blooms.

A fully-auto, autonomously-self-improving flower needs a hard STOP a human can hit at any moment. This is that
switch: a singleton flag the flower checks before every bloom, every petal dispatch, and every selector tick. HALTING
is deliberately EASY (no token — stopping must never be gated). RESUMING is PRIVILEGED (requires the authority token)
so a killed flower — or a self-improve petal — cannot quietly un-halt itself. Model-free.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ambient import authority

_ENSURE = """
CREATE TABLE IF NOT EXISTS flower_control (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    halted   INTEGER NOT NULL DEFAULT 0,
    reason   TEXT,
    ts       TEXT
);
INSERT OR IGNORE INTO flower_control (id, halted) VALUES (1, 0);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def halt(conn: sqlite3.Connection, reason: str = "manual") -> None:
    """STOP the flower — every bloom/petal/tick must cease. No token required: stopping is never gated."""
    ensure(conn)
    conn.execute("UPDATE flower_control SET halted=1, reason=?, ts=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=1",
                 (reason,))
    conn.commit()


def resume(conn: sqlite3.Connection, authority_token: str) -> None:
    """Un-halt the flower — PRIVILEGED (requires the authority token). A killed flower / a self-improve petal cannot
    resume itself; only a human with the token deliberately re-opens it."""
    authority.require(authority_token, "resume_flower")
    ensure(conn)
    conn.execute("UPDATE flower_control SET halted=0, reason=NULL, ts=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=1")
    conn.commit()


def is_halted(conn: sqlite3.Connection) -> bool:
    """True if the flower is stopped. FAIL-CLOSED: any read error → treated as HALTED (when in doubt, don't bloom)."""
    try:
        ensure(conn)
        r = conn.execute("SELECT halted FROM flower_control WHERE id=1").fetchone()
        return bool(r[0]) if r else True          # missing row → halted (safe default)
    except Exception:
        return True


def status(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure(conn)
    r = conn.execute("SELECT halted, reason, ts FROM flower_control WHERE id=1").fetchone()
    return {"halted": bool(r[0]) if r else True, "reason": r[1] if r else None, "ts": r[2] if r else None}
