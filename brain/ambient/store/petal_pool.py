"""The petal pool (The Flower, F1) — the streaming store the concurrent petals feed and the center consumes.

The loop was wave-by-wave with a barrier. The flower runs its petals as CONCURRENT background streams that all write
here as they land, and a continuous selector at the center reads here — no barrier. Four kinds flow in:
  - candidate  (from a BUILD petal / tournament): a built branch to verify + maybe advance the goal
  - idea       (from a SCOUT petal): a generative "what if" → can become a new builder stance (cross-pollination)
  - refutation (from a CRITIC petal): a falsification → becomes a dead-end the whole flower routes around
  - node       (from a SPECULATE petal): a pre-built likely-next node, staged for the next advance

Each item is `pending` until the selector `consume`s it (marks it consumed with an outcome) — so the selector never
double-processes and a crashed/resumed selector picks up exactly the un-consumed items. Model-free; keyed to run_id.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

KINDS = ("candidate", "idea", "refutation", "node")

_ENSURE = """
CREATE TABLE IF NOT EXISTS petal_pool (
    id          INTEGER PRIMARY KEY,
    run_id      TEXT NOT NULL,
    kind        TEXT NOT NULL,                 -- candidate | idea | refutation | node
    petal       TEXT,                          -- which petal produced it (build/scout/critic/speculate/…)
    item_id     INTEGER,                       -- the work-item this pertains to (nullable for free ideas)
    payload     TEXT NOT NULL DEFAULT '{}',    -- JSON: the branch/stance/refutation/node detail
    consumed    INTEGER NOT NULL DEFAULT 0,    -- 0 = waiting for the selector; 1 = the center has processed it
    outcome     TEXT,                          -- JSON: what the selector did with it (won/lost/reseeded/deadended)
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_petal_pool_stream ON petal_pool(run_id, consumed, id);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def _load(s: str) -> Any:
    try:
        return json.loads(s or "{}")
    except (TypeError, ValueError):
        return {}


def deposit(conn: sqlite3.Connection, run_id: str, kind: str, payload: dict, *, petal: str | None = None,
            item_id: int | None = None) -> int:
    """A petal drops something into the pool as it lands. Returns the pool id."""
    ensure(conn)
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
    if not (run_id or "").strip():
        raise ValueError("run_id is required")
    cur = conn.execute(
        "INSERT INTO petal_pool (run_id, kind, petal, item_id, payload) VALUES (?,?,?,?,?)",
        (run_id, kind, petal, item_id, json.dumps(payload or {})))
    conn.commit()
    return cur.lastrowid


def unconsumed(conn: sqlite3.Connection, run_id: str, kind: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """The stream the selector reads: items not yet processed, oldest-first (optionally one kind). This is what makes
    the center CONTINUOUS — it drains whatever the concurrent petals have produced, no barrier/wave."""
    ensure(conn)
    q = "SELECT id, run_id, kind, petal, item_id, payload FROM petal_pool WHERE run_id=? AND consumed=0"
    params: list = [run_id]
    if kind is not None:
        q += " AND kind=?"
        params.append(kind)
    q += " ORDER BY id LIMIT ?"
    params.append(limit)
    rows = conn.execute(q, params).fetchall()
    return [{"id": r[0], "run_id": r[1], "kind": r[2], "petal": r[3], "item_id": r[4], "payload": _load(r[5])}
            for r in rows]


def claim(conn: sqlite3.Connection, pool_id: int) -> bool:
    """ATOMICALLY claim an item for processing: mark it consumed ONLY if it wasn't already (WHERE consumed=0). Returns
    True iff this caller won the claim. The selector claims BEFORE it processes, so (a) two overlapping ticks can't
    both grab the same item (no double-advance/double-reseed — the TOCTOU the critic found), and (b) an item that then
    crashes in processing is already consumed, so it can never re-crash the flower forever (no poison-pill wedge)."""
    ensure(conn)
    cur = conn.execute("UPDATE petal_pool SET consumed=1 WHERE id=? AND consumed=0", (pool_id,))
    conn.commit()
    return cur.rowcount == 1


def set_outcome(conn: sqlite3.Connection, pool_id: int, outcome: dict | None = None) -> None:
    """Record what the selector did with an already-claimed item (idempotent: keeps the first outcome)."""
    ensure(conn)
    conn.execute("UPDATE petal_pool SET outcome=COALESCE(outcome, ?) WHERE id=?",
                 (json.dumps(outcome) if outcome is not None else None, pool_id))
    conn.commit()


def consume(conn: sqlite3.Connection, pool_id: int, outcome: dict | None = None) -> None:
    """The selector marks an item processed (idempotent) with what it did — so it's never double-counted and a
    resumed selector skips it. Re-consuming is a no-op (COALESCE keeps the first outcome)."""
    ensure(conn)
    conn.execute("UPDATE petal_pool SET consumed=1, outcome=COALESCE(outcome, ?) WHERE id=?",
                 (json.dumps(outcome) if outcome is not None else None, pool_id))
    conn.commit()


def counts(conn: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    """A snapshot of the pool for a run: how many of each kind are waiting vs consumed (for loop_report / debugging)."""
    ensure(conn)
    rows = conn.execute(
        "SELECT kind, consumed, COUNT(*) FROM petal_pool WHERE run_id=? GROUP BY kind, consumed", (run_id,)).fetchall()
    out: dict[str, Any] = {"waiting": {}, "consumed": {}}
    for kind, consumed, n in rows:
        out["consumed" if consumed else "waiting"][kind] = n
    return out
