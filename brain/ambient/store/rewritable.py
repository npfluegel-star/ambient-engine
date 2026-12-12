"""Human-designated rewritable allowlist (Deeper Dream, Pillar 1) — the boundary of what the self-rewrite loop
may touch, and NOTHING is inside it until a human puts it there.

The self-rewrite gate must be DEFAULT-DENY the safe way: a capability is FROZEN unless a human has explicitly
designated it rewritable. Enumerating the frozen judge-set instead (a denylist) is fail-OPEN — any judge capability
whose name the denylist forgets ('grader', 'scorer', 'rubric', 'evaluator', a re-labelled Standard) would slip
through and the loop could rewrite its own feedback. Flipping it: the loop may propose a rewrite ONLY for names on
this human-authored allowlist; everything else — including anything the system doesn't recognise — is frozen. This
keeps the Standard human-anchored (Schaul's theorem): the human alone decides the perimeter the loop operates in.

Model-free. One row per rewritable capability. Designation is a privileged, audited act (the MCP tool is the surface).
"""

from __future__ import annotations

import sqlite3

_ENSURE = """
CREATE TABLE IF NOT EXISTS rewritable_allowlist (
    capability   TEXT PRIMARY KEY,
    designated_by TEXT NOT NULL,               -- WHO allowed the loop to touch this (a human)
    notes         TEXT,
    ts            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def designate(conn: sqlite3.Connection, capability: str, designated_by: str, notes: str | None = None,
              authority_token: str | None = None) -> None:
    """Allow the self-rewrite loop to propose rewrites of `capability`. A PRIVILEGED human act: it requires the
    authority token (fail-closed) — `designated_by` is only audit metadata, since a caller can assert any name. Without
    a valid token this raises PermissionError, so an autonomous/injected flow cannot open its own rewrite perimeter."""
    from ambient import authority
    authority.require(authority_token, f"designate_rewritable:{capability}")
    ensure(conn)
    if not (capability or "").strip() or not (designated_by or "").strip():
        raise ValueError("capability and designated_by are required")
    conn.execute(
        "INSERT INTO rewritable_allowlist (capability, designated_by, notes) VALUES (?,?,?) "
        "ON CONFLICT(capability) DO UPDATE SET designated_by=excluded.designated_by, notes=excluded.notes, "
        "ts=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
        (capability.strip(), designated_by.strip(), notes))


def revoke(conn: sqlite3.Connection, capability: str) -> None:
    """Take a capability back out of the loop's reach (re-freeze it)."""
    ensure(conn)
    conn.execute("DELETE FROM rewritable_allowlist WHERE capability=?", (capability.strip() if capability else "",))


def is_rewritable(conn: sqlite3.Connection, capability: str) -> bool:
    """True only if a human has explicitly designated this capability rewritable. Default (unknown) → False."""
    ensure(conn)
    return conn.execute("SELECT 1 FROM rewritable_allowlist WHERE capability=?",
                        (capability,)).fetchone() is not None


def listing(conn: sqlite3.Connection) -> list[dict]:
    """Every capability the human has opened to the loop."""
    ensure(conn)
    rows = conn.execute(
        "SELECT capability, designated_by, notes, ts FROM rewritable_allowlist ORDER BY capability").fetchall()
    return [{"capability": r[0], "designated_by": r[1], "notes": r[2], "ts": r[3]} for r in rows]
