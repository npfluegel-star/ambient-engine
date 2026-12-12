"""Work-item DAG for an autonomous run (Autonomous Loop, Phase 1) — the missing state machine.

The audit found the loop's work-items live only in `/loop-engineer`'s markdown or `/plan`'s in-context head — nothing
persists them. This store is that persistence: one row per work-item, keyed to a run's `run_id` (the same id the brace
uses), with dependencies and status. The DRIVER reads the ready-set from here, dispatches builders, and advances items;
because state lives in the DB (not the driver's context), a fresh session RESUMES a run exactly where the last left off.

Model-free. Status lifecycle: pending → building → verifying → {done | pending(retry) | dead | escalated}.
An item is RUNNABLE when it is `pending` AND every dependency is `done` (dependency-gated ready-set).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

STATUSES = ("pending", "building", "verifying", "done", "dead", "escalated")
TERMINAL = ("done", "dead", "escalated")     # sticky — an item here is settled; do not re-derive it
_TERMINAL = TERMINAL                          # back-compat alias

_ENSURE = """
CREATE TABLE IF NOT EXISTS work_items (
    id              INTEGER PRIMARY KEY,
    run_id          TEXT NOT NULL,
    title           TEXT NOT NULL,
    detail          TEXT,
    deps            TEXT NOT NULL DEFAULT '[]',   -- JSON list of work_item ids this depends on
    status          TEXT NOT NULL DEFAULT 'pending',
    capability      TEXT,                          -- the sealed-oracle capability this item is judged against
    worktree_branch TEXT,
    verdict         TEXT,                         -- JSON of the winning candidate's evidence (or failure reason)
    attempts        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_work_items_run ON work_items(run_id, status);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(work_items)").fetchall()}
    if "capability" not in cols:      # migrate a pre-capability table (added 2026-07-29, the promote-gate spine)
        conn.execute("ALTER TABLE work_items ADD COLUMN capability TEXT")


def _load(s: str) -> list:
    try:
        v = json.loads(s or "[]")
        return v if isinstance(v, list) else []
    except (TypeError, ValueError):
        return []


def _load_verdict(s: str | None) -> Any:
    """A verdict is a DICT, not a list. `_load` (list-only) silently turned every stored verdict into `[]` on
    read — so `run_report`'s `merged_to_main` could never have seen a `merged` flag even once it was written.
    Fixed 2026-07-29: preserve dicts (and tolerate a legacy list)."""
    if not s:
        return None
    try:
        v = json.loads(s)
    except (TypeError, ValueError):
        return None
    return v if isinstance(v, (dict, list)) else None


def _row(r) -> dict[str, Any]:
    return {"id": r[0], "run_id": r[1], "title": r[2], "detail": r[3], "deps": _load(r[4]),
            "status": r[5], "worktree_branch": r[6], "verdict": _load_verdict(r[7]),
            "attempts": r[8], "created_at": r[9], "updated_at": r[10], "capability": r[11]}


# capability is appended LAST so the positional indices above stay stable for a migrated (pre-capability) table.
_COLS = ("id, run_id, title, detail, deps, status, worktree_branch, verdict, attempts, created_at, updated_at, "
         "capability")


def add_plan(conn: sqlite3.Connection, run_id: str, items: list[dict]) -> list[int]:
    """Persist a decomposed DAG. Each item = {key, title, detail?, deps?:[keys], capability?}. `capability` names the
    SEALED ORACLE this item will be judged against at promote time (engine.promote_gate) — set it at creation, before
    any builder runs, so the bar is fixed in advance. An item with no capability can never be merged (fail-closed).
    `key` is a caller-local label used
    to express dependencies; it's resolved to the assigned work_item ids here. Returns the ids in input order.
    Rejects an unknown dep key (fail-closed — a malformed DAG must not silently create a dangling dependency)."""
    ensure(conn)
    if not (run_id or "").strip():
        raise ValueError("run_id is required")

    # VALIDATE THE WHOLE KEY-GRAPH FIRST — before touching the DB — so a malformed DAG persists NOTHING (fail-closed).
    # (audit: duplicate keys silently overwrote a dep target; self-deps/cycles were accepted and deadlocked invisibly;
    # a whitespace-only title passed the truthy check.)
    keys: list[str] = []
    for it in items:
        if not str(it.get("title") or "").strip():
            raise ValueError("each work-item needs a non-empty title")
        key = str(it.get("key") or it.get("title") or "").strip()
        if key in keys:
            raise ValueError(f"duplicate work-item key {key!r} — keys must be unique to resolve dependencies")
        keys.append(key)
    keyset = set(keys)
    graph: dict[str, list[str]] = {}
    for it, key in zip(items, keys):
        deps = [str(d).strip() for d in (it.get("deps") or [])]
        for d in deps:
            if d not in keyset:
                raise ValueError(f"work-item '{it.get('title')}' depends on unknown key {d!r}")
        if key in deps:
            raise ValueError(f"work-item {key!r} depends on itself")
        graph[key] = deps

    _WHITE, _GREY, _BLACK = 0, 1, 2                       # DFS cycle detection over the key-graph
    color = dict.fromkeys(keys, _WHITE)

    def _visit(k: str, stack: tuple) -> None:
        color[k] = _GREY
        for d in graph[k]:
            if color[d] == _GREY:
                raise ValueError(f"dependency cycle: {' → '.join(stack + (k, d))}")
            if color[d] == _WHITE:
                _visit(d, stack + (k,))
        color[k] = _BLACK

    for k in keys:
        if color[k] == _WHITE:
            _visit(k, ())

    # graph is a valid DAG → now insert (deps empty), then resolve keys → ids
    key_to_id: dict[str, int] = {}
    ids: list[int] = []
    for it, key in zip(items, keys):
        cap = str(it.get("capability") or "").strip() or None
        cur = conn.execute(
            "INSERT INTO work_items (run_id, title, detail, deps, capability) VALUES (?,?,?,'[]',?)",
            (run_id, it["title"], it.get("detail"), cap))
        key_to_id[key] = cur.lastrowid
        ids.append(cur.lastrowid)
    for it, iid in zip(items, ids):
        dep_ids = [key_to_id[str(d).strip()] for d in (it.get("deps") or [])]
        conn.execute("UPDATE work_items SET deps=? WHERE id=?", (json.dumps(dep_ids), iid))
    conn.commit()
    return ids


def items(conn: sqlite3.Connection, run_id: str) -> list[dict]:
    ensure(conn)
    rows = conn.execute(f"SELECT {_COLS} FROM work_items WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
    return [_row(r) for r in rows]


def get(conn: sqlite3.Connection, item_id: int) -> dict | None:
    ensure(conn)
    r = conn.execute(f"SELECT {_COLS} FROM work_items WHERE id=?", (item_id,)).fetchone()
    return _row(r) if r else None


def ready_set(conn: sqlite3.Connection, run_id: str) -> list[dict]:
    """The runnable items: status='pending' AND every dependency is 'done'. Dependency-gated — an item whose deps
    aren't all done is NOT returned (it waits). Deterministic order (by id)."""
    all_items = {it["id"]: it for it in items(conn, run_id)}
    done = {i for i, it in all_items.items() if it["status"] == "done"}
    ready = []
    for it in all_items.values():
        if it["status"] == "pending" and all(d in done for d in it["deps"]):
            ready.append(it)
    return ready


def set_status(conn: sqlite3.Connection, item_id: int, status: str, *, verdict: dict | None = None,
               worktree_branch: str | None = None) -> None:
    ensure(conn)
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}, got {status!r}")
    conn.execute(
        "UPDATE work_items SET status=?, "
        "verdict=COALESCE(?, verdict), worktree_branch=COALESCE(?, worktree_branch), "
        "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
        (status, json.dumps(verdict) if verdict is not None else None, worktree_branch, item_id))
    conn.commit()


def record_attempt(conn: sqlite3.Connection, item_id: int) -> int:
    """Increment an item's attempt counter (feeds the loop-health thrash/max-attempt guard). Returns the new count."""
    ensure(conn)
    conn.execute("UPDATE work_items SET attempts=attempts+1, updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                 "WHERE id=?", (item_id,))
    conn.commit()
    r = conn.execute("SELECT attempts FROM work_items WHERE id=?", (item_id,)).fetchone()
    return r[0] if r else 0


def progress(conn: sqlite3.Connection, run_id: str) -> dict[str, Any]:
    """Run progress snapshot. complete = every item terminal (done/dead/escalated) AND nothing still runnable."""
    its = items(conn, run_id)
    by = {}
    for it in its:
        by[it["status"]] = by.get(it["status"], 0) + 1
    total = len(its)
    terminal = sum(by.get(s, 0) for s in _TERMINAL)
    runnable = len(ready_set(conn, run_id))
    in_flight = by.get("building", 0) + by.get("verifying", 0)
    return {"total": total, "by_status": by, "done": by.get("done", 0),
            "runnable": runnable, "in_flight": in_flight,
            "complete": total > 0 and terminal == total and runnable == 0 and in_flight == 0}


def by_status(conn: sqlite3.Connection, status: str, *, run_id: str | None = None) -> list[dict]:
    """Every work-item in `status`, ACROSS runs unless `run_id` narrows it (deterministic order, by id).

    The rest of this store is run-scoped, which is exactly why the orphaned work went unseen: nothing could ask
    "what is pending anywhere?" without already knowing the run_id — and the run_id lived in a session that had
    ended. This is the cross-run read the merge-ready surface and the triage pass both need."""
    ensure(conn)
    if status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}, got {status!r}")
    if run_id:
        rows = conn.execute(f"SELECT {_COLS} FROM work_items WHERE status=? AND run_id=? ORDER BY id",
                            (status, run_id)).fetchall()
    else:
        rows = conn.execute(f"SELECT {_COLS} FROM work_items WHERE status=? ORDER BY id", (status,)).fetchall()
    return [_row(r) for r in rows]


def runs_by_status(conn: sqlite3.Connection, status: str) -> list[dict]:
    """Per-run rollup for a status: [{run_id, count, newest, oldest}] newest-first. Cheap enough for a hook."""
    ensure(conn)
    rows = conn.execute(
        "SELECT run_id, COUNT(*), MAX(updated_at), MIN(created_at) FROM work_items WHERE status=? "
        "GROUP BY run_id ORDER BY MAX(updated_at) DESC", (status,)).fetchall()
    return [{"run_id": r[0], "count": r[1], "newest": r[2], "oldest": r[3]} for r in rows]


def blocked_by_escalation(conn: sqlite3.Connection, run_id: str) -> list[dict]:
    """Items stuck pending because a dependency was escalated/dead (can never become runnable without a human).
    These are what the driver surfaces to the user alongside the escalated items themselves."""
    all_items = {it["id"]: it for it in items(conn, run_id)}
    stuck = []
    for it in all_items.values():
        if it["status"] == "pending":
            for d in it["deps"]:
                dep = all_items.get(d)
                if dep and dep["status"] in ("dead", "escalated"):
                    stuck.append(it)
                    break
    return stuck
