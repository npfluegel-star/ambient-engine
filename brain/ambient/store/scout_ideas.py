"""Scout ideas — the GENERATIVE idea pool (Braced Core, Flexible Limbs).

The user already has strong ADVERSARIAL sub-agents (cub-critic "you're wrong", the redline gate, the ceiling "dream
bigger"). The gap he named: a GENERATIVE counterpart — agents that run ALONGSIDE a build asking "what if / another
path / an add-on" and deposit ideas into a non-blocking pool the core can pull from. This is that pool.

A scout deposits an idea keyed by `task_signature` (so a running build recalls the ideas relevant to it, like
store/deadends). Each idea has a `kind` (alt_path | add_on | tangent | design) and a `testable_gain` (what measurable
improvement it claims — the auto-integrate gate verifies this). Lifecycle: `proposed` (default) → the gate either
auto-`integrated` it (a measured win, evidence logged) or it waits for the user's verdict `pursue | park | no`. A
`pursue` routes to /plan, exactly like friction/violation candidates.

Model-free store. Deduped on `signature` (kind + normalized idea); a re-scan refreshes without losing status.
Mirrors store/friction.py (candidate → verdict). Read-only toward the outside world.
"""

from __future__ import annotations

import sqlite3
from typing import Any

KINDS = ("alt_path", "add_on", "tangent", "design")
VERDICTS = ("pursue", "park", "no")          # the user's oracle
_SYSTEM_STATUS = ("proposed", "integrated")  # set by the system, not the user

_ENSURE = """
CREATE TABLE IF NOT EXISTS scout_ideas (
    id             INTEGER PRIMARY KEY,
    ts             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    signature      TEXT NOT NULL UNIQUE,      -- dedup key: kind + normalized idea
    task_signature TEXT NOT NULL,             -- the build this idea is about (recall key, like dead_ends)
    kind           TEXT NOT NULL,             -- alt_path | add_on | tangent | design
    idea_text      TEXT NOT NULL,             -- the proposal ("here's another door")
    proposer       TEXT,                      -- WHO scouted it (the auto-integrate gate requires an INDEPENDENT verifier)
    rationale      TEXT,                      -- why it might beat the current path
    testable_gain  TEXT,                      -- the measurable improvement it claims (what the gate checks)
    score          REAL NOT NULL DEFAULT 0,   -- rank key for the review queue
    status         TEXT NOT NULL DEFAULT 'proposed',  -- proposed | integrated | pursue | park | no
    evidence       TEXT,                      -- the auto-integrate gate's result (JSON) when integrated
    note           TEXT,
    decided_at     TEXT,
    schema_v       INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_scout_task ON scout_ideas(task_signature);
CREATE INDEX IF NOT EXISTS idx_scout_status ON scout_ideas(status);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)
    # migration: an earlier scout_ideas table predates `proposer` — add it so the provenance gate has an author.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(scout_ideas)").fetchall()}
    if "proposer" not in cols:
        conn.execute("ALTER TABLE scout_ideas ADD COLUMN proposer TEXT")


def upsert(conn: sqlite3.Connection, c: dict[str, Any]) -> None:
    """Deposit a scouted idea, or refresh it on a re-scan (status preserved). Requires signature, task_signature,
    kind ∈ KINDS, idea_text."""
    ensure(conn)
    kind = (c.get("kind") or "").strip().lower()
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, got {c.get('kind')!r}")
    for k in ("signature", "task_signature", "idea_text"):
        if not (c.get(k) or "").strip():
            raise ValueError(f"{k} is required")
    conn.execute(
        "INSERT INTO scout_ideas (signature, task_signature, kind, idea_text, proposer, rationale, testable_gain, "
        "score) VALUES (:signature,:task_signature,:kind,:idea_text,:proposer,:rationale,:testable_gain,:score) "
        "ON CONFLICT(signature) DO UPDATE SET rationale=excluded.rationale, "
        "testable_gain=excluded.testable_gain, score=excluded.score, idea_text=excluded.idea_text",
        {"signature": c["signature"].strip(), "task_signature": c["task_signature"].strip(), "kind": kind,
         "idea_text": c["idea_text"].strip(), "proposer": (c.get("proposer") or "").strip() or None,
         "rationale": c.get("rationale"), "testable_gain": c.get("testable_gain"),
         "score": float(c.get("score", 0.0))})


def record_verdict(conn: sqlite3.Connection, signature: str, verdict: str, note: str | None = None) -> bool:
    """The user's verdict on an idea: 'pursue' (→ /plan) | 'park' | 'no'. The human oracle. Won't override an idea the
    gate already auto-integrated."""
    ensure(conn)
    v = (verdict or "").strip().lower()
    if v not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}, got {verdict!r}")
    cur = conn.execute(
        "UPDATE scout_ideas SET status=?, note=?, decided_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
        "WHERE signature=? AND status NOT IN ('integrated')", (v, note, signature))
    conn.commit()
    return cur.rowcount > 0


def record_integration(conn: sqlite3.Connection, signature: str, evidence: str) -> bool:
    """The auto-integrate gate folded this idea into the run — status=integrated + the measured evidence. Only the
    gate calls this (a scout can't self-integrate)."""
    ensure(conn)
    cur = conn.execute(
        "UPDATE scout_ideas SET status='integrated', evidence=?, decided_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') "
        "WHERE signature=?", (evidence, signature))
    conn.commit()
    return cur.rowcount > 0


def _as_dict(r: sqlite3.Row) -> dict[str, Any]:
    return dict(r)


def get(conn: sqlite3.Connection, signature: str) -> dict[str, Any] | None:
    """One idea by signature (or None) — the auto-integrate gate reads it to check the proposer + existence."""
    ensure(conn)
    r = conn.execute("SELECT * FROM scout_ideas WHERE signature=?", (signature,)).fetchone()
    return _as_dict(r) if r else None


def for_task(conn: sqlite3.Connection, task_signature: str, limit: int = 12) -> list[dict[str, Any]]:
    """Ideas relevant to a running build (highest score first) — what the inject hook feeds the core."""
    ensure(conn)
    return [_as_dict(r) for r in conn.execute(
        "SELECT * FROM scout_ideas WHERE task_signature=? ORDER BY score DESC LIMIT ?",
        (task_signature, limit)).fetchall()]


def _tokens(text: str) -> set[str]:
    return {w for w in "".join(c if c.isalnum() else " " for c in (text or "").lower()).split() if len(w) > 2}


def relevant(conn: sqlite3.Connection, query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Token-overlap recall (no embed — cheap enough for the per-prompt inject hook): scout ideas whose task/idea
    text overlaps the query, ranked by overlap × score. Only surfaces still-actionable ideas (proposed|integrated)."""
    ensure(conn)
    q = _tokens(query)
    if not q:
        return []
    scored = []
    for r in conn.execute(
            "SELECT * FROM scout_ideas WHERE status IN ('proposed','integrated')").fetchall():
        d = dict(r)
        overlap = len(q & _tokens(f"{d['task_signature']} {d['idea_text']}"))
        if overlap >= 2:
            scored.append((overlap + d["score"], d))
    scored.sort(key=lambda t: t[0], reverse=True)
    return [d for _, d in scored[:limit]]


def list_open(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    """Un-decided ideas (not yet integrated or given a the user verdict) — the /scout review queue, best first."""
    ensure(conn)
    return [_as_dict(r) for r in conn.execute(
        "SELECT * FROM scout_ideas WHERE status='proposed' ORDER BY score DESC LIMIT ?", (limit,)).fetchall()]


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure(conn)
    total = conn.execute("SELECT COUNT(*) c FROM scout_ideas").fetchone()["c"]
    by_s = {r["status"]: r["c"] for r in conn.execute(
        "SELECT status, COUNT(*) c FROM scout_ideas GROUP BY status").fetchall()}
    return {"total": total, "by_status": by_s, "integrated": by_s.get("integrated", 0)}
