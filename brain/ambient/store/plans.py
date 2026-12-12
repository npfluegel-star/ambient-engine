"""Plan-gold repository: persist the user's accept/reject verdicts on ORCHESTRATION PLANS.

The L2 frontier program's connective tissue. Model-free. A plan is a candidate task-DAG
rendered as text with a measured TOPOLOGY (fan-out width, depth, parallel ratio, verify
gates, speculative branches). The verdict is the user's ORACLE grade — the ONLY path to a label
(mirrors store/styles.py::grade). Nothing here scores or acts on a plan; it is the reviewable
gold set the calibrated plan-scorer (drive/plan_reward.py) trains on once real plan-gold accrues.

Append-only GOLD discipline (mirrors style_grades):
  * Every `record()` inserts a new row — the correction history is never overwritten.
  * `plan_id` is an EXACT content hash of (task, plan_text). Re-grading the SAME plan appends
    a correction row with the SAME plan_id; the LATEST verdict per plan_id wins on read.
  * DISTINCT plans get DISTINCT plan_ids and can NEVER collide — the hash is over the full
    normalized text, not a truncated/coarse key (the lesson of the judgments dedup bug, where
    an 80-char signature could drop distinct moments).

DDL kept in schema.sql (canonical); mirrored here as an idempotent `ensure()` so the store
works against a DB predating a full re-init — same pattern as store/styles.py.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

VERDICTS = ("accept", "reject")

_ENSURE = """
CREATE TABLE IF NOT EXISTS plan_verdicts (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    plan_id     TEXT NOT NULL,
    task        TEXT NOT NULL,
    plan_text   TEXT NOT NULL,
    topology    TEXT NOT NULL,
    verdict     TEXT NOT NULL,
    note        TEXT,
    schema_v    INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_plan_verdicts_plan ON plan_verdicts(plan_id);
CREATE INDEX IF NOT EXISTS idx_plan_verdicts_ts   ON plan_verdicts(ts);

-- Closed-loop link: which session EXECUTED an approved plan. Joins the PROPOSED topology
-- (plan_verdicts) to the ACTUAL topology + outcome that session produced (code_sessions +
-- code_prompts, via Track B) → eventually "did following the plan help". Instrument only; no learner.
CREATE TABLE IF NOT EXISTS plan_outcomes (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    plan_id     TEXT NOT NULL,
    session_id  TEXT,
    note        TEXT
);
CREATE INDEX IF NOT EXISTS idx_plan_outcomes_plan ON plan_outcomes(plan_id);
"""

_INSERT = """
INSERT INTO plan_verdicts (plan_id, task, plan_text, topology, verdict, note)
VALUES (:plan_id, :task, :plan_text, :topology, :verdict, :note)
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def content_sig(task: str, plan_text: str) -> str:
    """EXACT content hash of a plan = sha256 of the whitespace-normalized (task || plan_text).

    Exact, not coarse: two genuinely-distinct plans cannot collide; re-submitting the identical
    plan+task is, by definition, the SAME plan → same id → a correction (latest verdict wins)."""
    norm = " ".join((task or "").split()) + "\x00" + " ".join((plan_text or "").split())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def record(conn: sqlite3.Connection, task: str, plan_text: str,
           topology: dict[str, Any] | str, verdict: str,
           note: str | None = None, plan_id: str | None = None) -> str:
    """Record the user's ORACLE verdict on a plan. `verdict`: 'accept' | 'reject'. Append-only
    (writes a new gold row every call). `plan_id` defaults to the exact content hash of
    (task, plan_text) so a re-grade of the same plan appends a correction. Returns the plan_id."""
    ensure(conn)
    v = (verdict or "").strip().lower()
    if v not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")
    if not (task or "").strip() or not (plan_text or "").strip():
        raise ValueError("task and plan_text are both required")
    pid = plan_id or content_sig(task, plan_text)
    topo = topology if isinstance(topology, str) else json.dumps(topology or {})
    conn.execute(_INSERT, {"plan_id": pid, "task": task, "plan_text": plan_text,
                           "topology": topo, "verdict": v, "note": note})
    return pid


def record_outcome(conn: sqlite3.Connection, plan_id: str, session_id: str | None = None,
                   note: str | None = None) -> int:
    """Link an APPROVED plan to the session that executed it — the closed-loop instrument. Later joins
    the proposed topology to the actual topology + outcome that session produced (Track B). Returns id."""
    ensure(conn)
    cur = conn.execute(
        "INSERT INTO plan_outcomes (plan_id, session_id, note) VALUES (?,?,?)",
        (plan_id, session_id, note))
    return cur.lastrowid


def outcomes(conn: sqlite3.Connection, plan_id: str | None = None) -> list[dict[str, Any]]:
    ensure(conn)
    if plan_id:
        rows = conn.execute("SELECT * FROM plan_outcomes WHERE plan_id = ? ORDER BY ts DESC",
                            (plan_id,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM plan_outcomes ORDER BY ts DESC LIMIT 200").fetchall()
    return [dict(r) for r in rows]


def _as_dict(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    try:
        d["topology"] = json.loads(d["topology"]) if d.get("topology") else {}
    except (TypeError, ValueError):
        d["topology"] = {}
    return d


def latest(conn: sqlite3.Connection, limit: int = 200) -> list[dict[str, Any]]:
    """The LATEST verdict per plan (deduped over the append-only correction history), newest
    first. This is the gold view — every distinct plan appears exactly once, with its current
    verdict."""
    ensure(conn)
    rows = conn.execute(
        "SELECT * FROM plan_verdicts p WHERE p.id = "
        "(SELECT MAX(p2.id) FROM plan_verdicts p2 WHERE p2.plan_id = p.plan_id) "
        "ORDER BY p.ts DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [_as_dict(r) for r in rows]


def gold_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The gold training set: latest-verdict-per-plan → {features(topology), label, weight, ...}.
    confidence 1.0 (all human). This is the ONLY data the plan-scorer trains/evals on — there is
    no weak/synthetic source for plans (the scorer is dormant until real plan-gold accrues)."""
    from ambient.drive import plan_features as feat

    out = []
    for d in latest(conn):
        out.append({
            "features": feat.row_features(d),
            "plan_id": d["plan_id"],
            "label": 1 if d["verdict"] == "accept" else 0,
            "weight": 1.0,
            "provenance": "gold",
        })
    return out


def accept_rate(conn: sqlite3.Connection) -> dict[str, Any]:
    """The user's directly-counted accept-rate over the gold set (latest-verdict-per-plan). The
    transparent majority-class rule the calibrated scorer must BEAT to earn promotion. A measured
    rate, never an invented index."""
    rows = gold_rows(conn)
    n = len(rows)
    accepts = sum(r["label"] for r in rows)
    return {"n": n, "accepts": accepts,
            "accept_rate": round(accepts / n, 3) if n else None}


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure(conn)
    total = conn.execute("SELECT COUNT(*) c FROM plan_verdicts").fetchone()["c"]
    distinct = conn.execute(
        "SELECT COUNT(DISTINCT plan_id) c FROM plan_verdicts").fetchone()["c"]
    return {"rows": total, "distinct_plans": distinct, "accept_rate": accept_rate(conn)}
