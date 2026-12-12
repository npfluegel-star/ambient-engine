"""Checkpoint ledger (Braced Core, Phase 2) — the run-budget accumulator + the filter's OWN calibration record.

Two things the meaningful-branch filter needs that no per-action signal can give (both surfaced by the Phase-1 scout
wave):
  1. A per-RUN cumulative budget (files touched / actions taken / tokens) so the 'big scope/cost' escalation trigger
     sees the RUN, not the single step — a run can drift huge while every step reads cheap+reversible. No per-task
     budget signal existed in the repo before this (CLAUDE.md's loop-engineer requires it).
  2. A record of the filter's OWN decisions + the user's later resolution, keyed by escalation_reason, so the filter is
     MEASURED (over-escalation vs missed-mistake) and its thresholds self-tune — mirroring store/decisions.py and fed
     by the autopilot reconcile pattern. Nothing scored the filter itself before; record_action_outcome only trains
     the per-action ladder.

Model-free. The HARD invariant calibration must protect: miss_rate on the IRREVERSIBLE subclass = 0 (an irreversible
action cleared and later undone is the one failure the whole filter exists to prevent).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

RESOLUTIONS = ("warranted", "false_alarm", "safe", "undone")   # escalate→{warranted|false_alarm}; clear→{safe|undone}

_ENSURE = """
CREATE TABLE IF NOT EXISTS run_budget (
    run_id         TEXT PRIMARY KEY,
    files          INTEGER NOT NULL DEFAULT 0,
    actions        INTEGER NOT NULL DEFAULT 0,
    tokens         INTEGER NOT NULL DEFAULT 0,
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TABLE IF NOT EXISTS checkpoint_decisions (
    id             INTEGER PRIMARY KEY,
    ts             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    run_id         TEXT,
    action_class   TEXT,
    reversibility  TEXT,                       -- reversible | compensable | irreversible (for the hard miss-rate check)
    decision       TEXT NOT NULL,              -- clear | reframe | escalate
    axis           TEXT,                       -- which axis set the decision (reversibility|scope_cost|novelty)
    reason         TEXT,
    checks         TEXT,                       -- JSON of the full per-axis sub-verdicts
    resolution     TEXT,                       -- the user's later verdict (RESOLUTIONS); NULL = un-resolved
    resolved_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_ckpt_decision ON checkpoint_decisions(decision);
CREATE INDEX IF NOT EXISTS idx_ckpt_resolution ON checkpoint_decisions(resolution);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def bump(conn: sqlite3.Connection, run_id: str, files: int = 0, actions: int = 0, tokens: int = 0) -> dict[str, Any]:
    """Add to a run's cumulative budget (monotonic within a run). Returns the new totals."""
    ensure(conn)
    if not (run_id or "").strip():
        raise ValueError("run_id is required")
    # Clamp deltas to >= 0: the accumulator is MONOTONIC within a run. A negative delta (a caller sign-error or bad
    # harness telemetry math) must not retroactively ERASE recorded spend and defeat the budget breaker (audit
    # fail-open #5). Spend only ever goes up; use reset() to start a run clean.
    def _nn(x: Any) -> int:                      # non-negative int; a garbage delta (None/str/list) coerces to 0
        try:
            return max(0, int(x))
        except (TypeError, ValueError):
            return 0
    df, da, dt = _nn(files), _nn(actions), _nn(tokens)
    conn.execute("INSERT INTO run_budget (run_id) VALUES (?) ON CONFLICT(run_id) DO NOTHING", (run_id,))
    conn.execute("UPDATE run_budget SET files=files+?, actions=actions+?, tokens=tokens+?, "
                 "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE run_id=?",
                 (df, da, dt, run_id))
    conn.commit()
    return get_budget(conn, run_id)


def get_budget(conn: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    """A run's cumulative budget (zeros if the run is new)."""
    ensure(conn)
    r = conn.execute("SELECT files, actions, tokens FROM run_budget WHERE run_id=?", (run_id,)).fetchone()
    return {"files": r[0], "actions": r[1], "tokens": r[2]} if r else {"files": 0, "actions": 0, "tokens": 0}


def reset(conn: sqlite3.Connection, run_id: str) -> None:
    """Start a run's budget clean (no cross-run bleed)."""
    ensure(conn)
    conn.execute("DELETE FROM run_budget WHERE run_id=?", (run_id,))
    conn.commit()


def record(conn: sqlite3.Connection, decision: dict, run_id: str | None = None,
           action_class: str | None = None) -> int:
    """Log a checkpoint decision (the classify() result) for later calibration. Returns the ledger id."""
    ensure(conn)
    checks = decision.get("checks") or {}
    rev = (checks.get("reversibility") or {}).get("evidence", {})
    cur = conn.execute(
        "INSERT INTO checkpoint_decisions (run_id, action_class, reversibility, decision, axis, reason, checks) "
        "VALUES (?,?,?,?,?,?,?)",
        (run_id, action_class, rev.get("reversibility") if isinstance(rev, dict) else None,
         decision.get("decision"), decision.get("axis"), decision.get("reason"),
         json.dumps(decision.get("checks") or {})))
    conn.commit()
    return cur.lastrowid


def record_outcome(conn: sqlite3.Connection, decision_id: int, resolution: str) -> bool:
    """The user's later verdict on a logged decision — the calibration signal. escalate→warranted|false_alarm;
    clear→safe|undone."""
    ensure(conn)
    if resolution not in RESOLUTIONS:
        raise ValueError(f"resolution must be one of {RESOLUTIONS}, got {resolution!r}")
    cur = conn.execute(
        "UPDATE checkpoint_decisions SET resolution=?, resolved_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
        (resolution, decision_id))
    conn.commit()
    return cur.rowcount > 0


def calibration(conn: sqlite3.Connection) -> dict[str, Any]:
    """How well-calibrated the filter is, from resolved decisions:
      over_escalation_rate = false_alarm / escalations      (nagging the user for nothing — the precision cost)
      miss_rate            = undone / clears                 (let a mistake through — the recall cost)
      miss_rate_irreversible = undone-among-cleared-irreversible / cleared-irreversible  (HARD: must be 0)"""
    ensure(conn)

    def _c(where: str, params=()) -> int:
        return conn.execute(f"SELECT COUNT(*) FROM checkpoint_decisions WHERE {where}", params).fetchone()[0]

    esc = _c("decision='escalate' AND resolution IS NOT NULL")
    false_alarm = _c("decision='escalate' AND resolution='false_alarm'")
    clears = _c("decision='clear' AND resolution IS NOT NULL")
    undone = _c("decision='clear' AND resolution='undone'")
    irr_clears = _c("decision='clear' AND reversibility='irreversible' AND resolution IS NOT NULL")
    irr_undone = _c("decision='clear' AND reversibility='irreversible' AND resolution='undone'")
    return {
        "escalations_resolved": esc, "clears_resolved": clears,
        "over_escalation_rate": round(false_alarm / esc, 3) if esc else None,
        "miss_rate": round(undone / clears, 3) if clears else None,
        "miss_rate_irreversible": round(irr_undone / irr_clears, 3) if irr_clears else 0.0,
        "irreversible_clears": irr_clears,   # should be ~0: an irreversible action should never be cleared
    }
