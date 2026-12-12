"""Self-rewrite ledger (Deeper Dream, Pillar 1) — the append-only record of every proposed edit to the system's
OWN code, its verdict, and a replayable evidence bundle.

When the meta-layer proposes rewriting one of the user's capabilities (an orchestration/tool/prompt), the decision and
the FULL evidence behind it are recorded here: which capability, who proposed it, the verdict (frozen | rejected |
admitted), the human-readable reasons, and the evidence bundle (the gate's checks — oracle pass, reversibility,
provenance — as JSON). This is the ASG-SI evidence bundle: hash-pinned and replayable, so a later replay against the
current Standard is a silent-regression / drift alarm. Append-only — a rewrite's history is never mutated. Model-free.
"""

from __future__ import annotations

import json
import sqlite3

VERDICTS = ("frozen", "rejected", "admitted")

_ENSURE = """
CREATE TABLE IF NOT EXISTS rewrite_ledger (
    id             INTEGER PRIMARY KEY,
    ts             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    capability     TEXT NOT NULL,
    author         TEXT NOT NULL,               -- who/what proposed the rewrite
    verdict        TEXT NOT NULL,               -- frozen | rejected | admitted
    reasons        TEXT NOT NULL,               -- JSON list of human-readable reasons
    evidence       TEXT NOT NULL,               -- JSON evidence bundle (the gate's checks)
    new_version    INTEGER                      -- capability_archive version created, if admitted
);
CREATE INDEX IF NOT EXISTS ix_rewrite_cap ON rewrite_ledger(capability);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def record(conn: sqlite3.Connection, capability: str, author: str, verdict: str,
           reasons: list[str], evidence: dict, new_version: int | None = None) -> int:
    """Append a rewrite decision + its evidence bundle. Returns the ledger id."""
    ensure(conn)
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")
    if not (capability or "").strip() or not (author or "").strip():
        raise ValueError("capability and author are required")
    cur = conn.execute(
        "INSERT INTO rewrite_ledger (capability, author, verdict, reasons, evidence, new_version) "
        "VALUES (?,?,?,?,?,?)",
        (capability.strip(), author.strip(), verdict, json.dumps(list(reasons or [])),
         json.dumps(evidence or {}), new_version))
    return cur.lastrowid


def for_capability(conn: sqlite3.Connection, capability: str) -> list[dict]:
    """The full proposal history for a capability, oldest first (the replayable evidence trail)."""
    ensure(conn)
    rows = conn.execute(
        "SELECT id, ts, capability, author, verdict, reasons, evidence, new_version FROM rewrite_ledger "
        "WHERE capability=? ORDER BY id ASC", (capability,)).fetchall()
    return [{"id": r[0], "ts": r[1], "capability": r[2], "author": r[3], "verdict": r[4],
             "reasons": json.loads(r[5]), "evidence": json.loads(r[6]), "new_version": r[7]} for r in rows]
