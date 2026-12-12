"""Outward-actuator allowlist — the explicit set of action-classes a human has permitted to auto-execute OUTWARD.

The audit's #1 finding: the reversibility gate could grant an executable verdict to an outward action purely on a
label heuristic + an earned track record. The honest fix is that no outward action reaches an auto/monitor
(unsupervised or human-on-the-loop EXECUTING) gate unless its exact class is on THIS human-curated allowlist.
Default-DENY: the list starts EMPTY, so with nothing wired, every outward action stays approve_before — the label
heuristic is never the sole authority for firing a real effect.

Adding to the allowlist is a privileged perimeter act (like designating a capability rewritable): it requires the
authority token, not a caller-supplied identity string. Model-free; one row per permitted class.
"""

from __future__ import annotations

import sqlite3

from ambient import authority

_ENSURE = """
CREATE TABLE IF NOT EXISTS actuator_allowlist (
    action_class TEXT PRIMARY KEY,
    allowed_by   TEXT,                          -- audit metadata (the TOKEN, not this, is the gate)
    note         TEXT,
    ts           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def allow(conn: sqlite3.Connection, action_class: str, authority_token: str, allowed_by: str = "owner",
          note: str | None = None) -> None:
    """Permit `action_class` to reach an executable outward gate. PRIVILEGED: requires the authority token
    (fail-closed — an asserted identity is not enough)."""
    authority.require(authority_token, f"allow_actuator:{action_class}")
    ac = (action_class or "").strip().lower()
    if not ac:
        raise ValueError("action_class is required")
    ensure(conn)
    conn.execute(
        "INSERT INTO actuator_allowlist (action_class, allowed_by, note) VALUES (?,?,?) "
        "ON CONFLICT(action_class) DO UPDATE SET allowed_by=excluded.allowed_by, note=excluded.note, "
        "ts=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
        (ac, allowed_by, note))


def disallow(conn: sqlite3.Connection, action_class: str, authority_token: str) -> None:
    """Remove an outward class from the allowlist (re-deny it). PRIVILEGED — requires the authority token."""
    authority.require(authority_token, f"disallow_actuator:{action_class}")
    ensure(conn)
    conn.execute("DELETE FROM actuator_allowlist WHERE action_class=?",
                 ((action_class or "").strip().lower(),))


def is_allowed(conn: sqlite3.Connection, action_class: str) -> bool:
    """True only if a human has explicitly allowlisted this outward class. Default (unknown) → False (deny)."""
    ensure(conn)
    return conn.execute("SELECT 1 FROM actuator_allowlist WHERE action_class=?",
                        ((action_class or "").strip().lower(),)).fetchone() is not None


def listing(conn: sqlite3.Connection) -> list[dict]:
    ensure(conn)
    rows = conn.execute(
        "SELECT action_class, allowed_by, note, ts FROM actuator_allowlist ORDER BY action_class").fetchall()
    return [{"action_class": r[0], "allowed_by": r[1], "note": r[2], "ts": r[3]} for r in rows]
