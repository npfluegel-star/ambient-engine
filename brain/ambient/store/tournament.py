"""Tournament / program-database store (Aggressive Waymo, Phase B) — the record of same-task best-of-N competitions.

When a task is competition-worthy, N implementations of the SAME task are built in parallel worktrees and RACED; the
oracle/critic scores them, the elite is merged, the losers are discarded (their best ideas harvested to the scout
pool). This store holds each tournament + its scored candidates — which doubles as the AlphaEvolve "program database"
that Phase C breeds from.

The non-negotiable (same discipline as qd_archive / promote_gate): only a VERIFIED candidate — one that actually
PASSED the cascade and wasn't refuted by the critic — is eligible to WIN. A candidate's score is a measured value,
never self-reported. Model-free. Append-only per candidate; one winner per tournament.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

_ENSURE = """
CREATE TABLE IF NOT EXISTS tournaments (
    id             INTEGER PRIMARY KEY,
    ts             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    task           TEXT NOT NULL,
    task_signature TEXT NOT NULL,
    n              INTEGER NOT NULL,
    status         TEXT NOT NULL DEFAULT 'open',   -- open | decided
    winner_id      INTEGER
);
CREATE TABLE IF NOT EXISTS tournament_candidates (
    id            INTEGER PRIMARY KEY,
    tournament_id INTEGER NOT NULL,
    approach      TEXT NOT NULL,               -- the angle/brief this candidate implemented
    branch        TEXT,                        -- the worktree branch it was built on
    built_by      TEXT,                        -- WHO built it (a builder agent)
    scored_by     TEXT,                        -- WHO scored it — must differ from built_by (no self-scoring)
    score         REAL NOT NULL DEFAULT 0,     -- measured (cascade + critic); 0 for unverified/refuted/self-scored
    verified      INTEGER NOT NULL DEFAULT 0,  -- passed the cascade AND critic-affirmed AND independently scored
    evidence      TEXT,                        -- JSON: cascade result + critic verdict
    status        TEXT NOT NULL DEFAULT 'scored',  -- scored | winner | discarded
    ts            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_tc_tournament ON tournament_candidates(tournament_id);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tournament_candidates)").fetchall()}
    for c in ("built_by", "scored_by"):
        if c not in cols:
            conn.execute(f"ALTER TABLE tournament_candidates ADD COLUMN {c} TEXT")


def start(conn: sqlite3.Connection, task: str, task_signature: str, n: int) -> int:
    ensure(conn)
    if not (task or "").strip():
        raise ValueError("task is required")
    cur = conn.execute("INSERT INTO tournaments (task, task_signature, n) VALUES (?,?,?)",
                       (task.strip(), task_signature, int(n)))
    conn.commit()
    return cur.lastrowid


def record_candidate(conn: sqlite3.Connection, tournament_id: int, approach: str, score: float,
                     verified: bool, branch: str | None = None, evidence: dict | None = None,
                     built_by: str | None = None, scored_by: str | None = None) -> dict:
    """Record one scored candidate. A candidate is only stored as verified (score>0, eligible to win) if `verified`
    is True AND it was INDEPENDENTLY scored — `scored_by` present and != `built_by` (a builder can't score its own
    build). Any violation forces verified=False + score=0. Returns {id, verified, reason}."""
    ensure(conn)
    bb = (built_by or "").strip()
    sb = (scored_by or "").strip()
    # Default-deny on provenance: BOTH the builder and scorer must be NAMED and DIFFERENT. Omitting built_by
    # (bb == "") used to read as "independent" and let a self-build slip to verified — audit breach #2-adjacent.
    independent = bool(bb) and bool(sb) and sb.lower() != bb.lower()
    ok = (verified is True) and independent
    reason = ("ok" if ok else
              ("not verified by the cascade/critic" if verified is not True else
               "self-scored or unknown provenance — need a NAMED scorer != a NAMED builder"))
    eff_score = float(score) if ok else 0.0
    cur = conn.execute(
        "INSERT INTO tournament_candidates (tournament_id, approach, branch, built_by, scored_by, score, verified, "
        "evidence) VALUES (?,?,?,?,?,?,?,?)",
        (tournament_id, (approach or "").strip(), branch, bb or None, sb or None, eff_score, 1 if ok else 0,
         json.dumps(evidence or {})))
    conn.commit()
    return {"id": cur.lastrowid, "verified": ok, "reason": reason}


def _row(r) -> dict[str, Any]:
    cols = ("id", "tournament_id", "approach", "branch", "built_by", "scored_by", "score", "verified",
            "evidence", "status", "ts")
    d = dict(zip(cols, r))
    d["verified"] = bool(d["verified"])
    try:
        d["evidence"] = json.loads(d["evidence"]) if d["evidence"] else {}
    except (json.JSONDecodeError, TypeError):
        d["evidence"] = {}
    return d


def candidates(conn: sqlite3.Connection, tournament_id: int) -> list[dict[str, Any]]:
    ensure(conn)
    return [_row(r) for r in conn.execute(
        "SELECT id, tournament_id, approach, branch, built_by, scored_by, score, verified, evidence, status, ts "
        "FROM tournament_candidates WHERE tournament_id=? ORDER BY score DESC", (tournament_id,)).fetchall()]


def set_winner(conn: sqlite3.Connection, tournament_id: int, candidate_id: int) -> None:
    ensure(conn)
    conn.execute("UPDATE tournament_candidates SET status='discarded' WHERE tournament_id=? AND id!=?",
                 (tournament_id, candidate_id))
    conn.execute("UPDATE tournament_candidates SET status='winner' WHERE id=?", (candidate_id,))
    conn.execute("UPDATE tournaments SET status='decided', winner_id=? WHERE id=?", (candidate_id, tournament_id))
    conn.commit()
