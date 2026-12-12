"""The brace (Braced Core, Phase 3) — the user's front-loaded spec that a run executes against.

The deadlift: the brace is the RIGID core. The user states it ONCE up front — the goal, the invariants that must hold, his
escalation thresholds (scope/cost caps, novelty appetite), and the scout budget — and then the run moves autonomously
against it: the checkpoint filter reads the brace's thresholds instead of the module defaults, the surrogate keeps the
goal fixed while re-framing the approach, and the stabilizer flags drift from the invariants. One active brace per run.

Model-free store. `invariants` + `thresholds` are JSON. A brace is set once and rarely changed (changing the brace
mid-run is itself a meaningful branch).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

_ENSURE = """
CREATE TABLE IF NOT EXISTS brace (
    run_id       TEXT PRIMARY KEY,
    goal         TEXT NOT NULL,
    invariants   TEXT NOT NULL DEFAULT '[]',   -- JSON list of must-hold statements (the rigid core)
    thresholds   TEXT NOT NULL DEFAULT '{}',   -- JSON: scope_files_cap / scope_actions_cap / scope_tokens_cap / novelty
    scout_budget INTEGER NOT NULL DEFAULT 4,   -- how many scouts to fan out per phase
    status       TEXT NOT NULL DEFAULT 'active',  -- active | done
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def set_brace(conn: sqlite3.Connection, run_id: str, goal: str, invariants: list[str] | None = None,
              thresholds: dict | None = None, scout_budget: int = 4) -> dict[str, Any]:
    """Front-load a run: pin the goal + invariants + escalation thresholds + scout budget. Returns the brace."""
    ensure(conn)
    if not (run_id or "").strip() or not (goal or "").strip():
        raise ValueError("run_id and goal are required")
    conn.execute(
        "INSERT INTO brace (run_id, goal, invariants, thresholds, scout_budget) VALUES (?,?,?,?,?) "
        "ON CONFLICT(run_id) DO UPDATE SET goal=excluded.goal, invariants=excluded.invariants, "
        "thresholds=excluded.thresholds, scout_budget=excluded.scout_budget, status='active'",
        (run_id.strip(), goal.strip(), json.dumps(list(invariants or [])), json.dumps(thresholds or {}),
         int(scout_budget)))
    conn.commit()
    return get(conn, run_id)


def get(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    """The brace for a run (or None). `invariants` + `thresholds` are decoded."""
    ensure(conn)
    r = conn.execute("SELECT run_id, goal, invariants, thresholds, scout_budget, status, created_at "
                     "FROM brace WHERE run_id=?", (run_id,)).fetchone()
    if not r:
        return None

    def _load(s, fallback):
        try:
            v = json.loads(s)
            return v if isinstance(v, type(fallback)) else fallback
        except (json.JSONDecodeError, TypeError):
            return fallback

    return {"run_id": r[0], "goal": r[1], "invariants": _load(r[2], []), "thresholds": _load(r[3], {}),
            "scout_budget": r[4], "status": r[5], "created_at": r[6]}


def thresholds(conn: sqlite3.Connection, run_id: str | None) -> dict[str, Any]:
    """Just the escalation thresholds for a run (empty dict if no brace) — what the checkpoint filter reads."""
    if not run_id:
        return {}
    b = get(conn, run_id)
    return (b or {}).get("thresholds", {})


def mark_done(conn: sqlite3.Connection, run_id: str) -> None:
    ensure(conn)
    conn.execute("UPDATE brace SET status='done' WHERE run_id=?", (run_id,))
    conn.commit()
