"""Style repository: persist grounded driving-style candidates + the user's grade verdicts.

Model-free. This is the store layer for the `drive/` spine. Candidates are proposed by the
miner (deterministic detection); the ONLY path to status='accepted' is `grade(verdict='accept')`,
which is called exclusively by the grade_style MCP tool (the user, the sole grader).

No composite "style score" is computed anywhere — ordering is over the raw measured axes
(consistency, frequency, effectiveness), each surfaced. See drive/rank.py.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

# DDL kept in schema.sql (canonical, applied by db.init). Mirrored here as an idempotent
# `ensure()` so the miner/tools/tests work against a DB that predates a full re-init —
# same pattern db.py uses to ensure the vec tables separately.
_ENSURE = """
CREATE TABLE IF NOT EXISTS style_catches (
    style_id      TEXT PRIMARY KEY,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    signature     TEXT NOT NULL UNIQUE,
    kind          TEXT NOT NULL,
    principle     TEXT,
    source        TEXT NOT NULL,
    frequency     INTEGER NOT NULL DEFAULT 0,
    applicable_n  INTEGER NOT NULL DEFAULT 0,
    effectiveness REAL,
    consistency   REAL,
    evidence      TEXT NOT NULL,
    provenance    TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'proposed',
    detector_v    INTEGER NOT NULL DEFAULT 1,
    schema_v      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_style_catches_status ON style_catches(status);
CREATE TABLE IF NOT EXISTS style_grades (
    id         INTEGER PRIMARY KEY,
    style_id   TEXT NOT NULL REFERENCES style_catches(style_id) ON DELETE CASCADE,
    signature  TEXT NOT NULL,
    verdict    TEXT NOT NULL,
    note       TEXT,
    ranked_at  REAL,
    ts         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_style_grades_style ON style_grades(style_id);
"""

_INSERT = """
INSERT OR IGNORE INTO style_catches
    (style_id, signature, kind, principle, source, frequency, applicable_n,
     effectiveness, consistency, evidence, provenance, status)
VALUES
    (:style_id, :signature, :kind, :principle, :source, :frequency, :applicable_n,
     :effectiveness, :consistency, :evidence, :provenance, 'proposed')
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def insert(conn: sqlite3.Connection, candidate: dict[str, Any]) -> str | None:
    """Insert one grounded candidate. Dedups on `signature` (INSERT OR IGNORE).

    `candidate` carries the measured evidence; `evidence`/`provenance` may be passed as
    Python objects (JSON-encoded here) or pre-encoded strings. Returns the style_id, or
    None if the signature already exists.
    """
    ensure(conn)
    ev = candidate.get("evidence")
    prov = candidate.get("provenance")
    row = {
        "style_id": candidate.get("style_id") or uuid.uuid4().hex,
        "signature": candidate["signature"],
        "kind": candidate["kind"],
        "principle": candidate.get("principle"),
        "source": candidate["source"],
        "frequency": int(candidate.get("frequency", 0)),
        "applicable_n": int(candidate.get("applicable_n", 0)),
        "effectiveness": candidate.get("effectiveness"),
        "consistency": candidate.get("consistency"),
        "evidence": ev if isinstance(ev, str) else json.dumps(ev or {}),
        "provenance": prov if isinstance(prov, str) else json.dumps(prov or []),
    }
    cur = conn.execute(_INSERT, row)
    return row["style_id"] if cur.rowcount else None


def _as_dict(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    for k in ("evidence", "provenance"):
        try:
            d[k] = json.loads(d[k]) if d.get(k) else ({} if k == "evidence" else [])
        except (TypeError, ValueError):
            pass
    return d


def get(conn: sqlite3.Connection, style_id: str) -> dict[str, Any] | None:
    ensure(conn)
    r = conn.execute("SELECT * FROM style_catches WHERE style_id = ?", (style_id,)).fetchone()
    return _as_dict(r) if r else None


def list_by_status(conn: sqlite3.Connection, status: str = "proposed",
                   limit: int = 50) -> list[dict[str, Any]]:
    """Ranked over the RAW measured axes — consistency, then frequency, then effectiveness.
    No composite score; each axis is surfaced in the returned rows."""
    ensure(conn)
    rows = conn.execute(
        "SELECT * FROM style_catches WHERE status = ? "
        "ORDER BY COALESCE(consistency, 0) DESC, frequency DESC, "
        "COALESCE(effectiveness, 0) DESC, created_at DESC LIMIT ?",
        (status, limit),
    ).fetchall()
    return [_as_dict(r) for r in rows]


def compact(d: dict[str, Any]) -> dict[str, Any]:
    """Compact projection of a style row for the /style-review queue (drops the evidence blob)."""
    return {
        "style_id": d["style_id"], "kind": d["kind"], "signature": d["signature"],
        "principle": d["principle"], "source": d["source"],
        "frequency": d["frequency"], "applicable_n": d["applicable_n"],
        "effectiveness": d["effectiveness"], "consistency": d["consistency"],
        "note": (d.get("evidence") or {}).get("note"),
        "created_at": d["created_at"],
    }


def list_open(conn: sqlite3.Connection, status: str = "proposed",
              limit: int = 50) -> list[dict[str, Any]]:
    """Compact projection for the /style-review queue (drops the full evidence blob)."""
    return [compact(d) for d in list_by_status(conn, status, limit)]


def balanced_batch(conn: sqlite3.Connection, source: str, n: int = 12) -> list[dict[str, Any]]:
    """A same-source DE-CONFOUNDING batch (Phase 2): the top-K (strongest by the raw axes → likely ACCEPTS) AND
    bottom-K (weakest → likely REJECTS) ungraded 'proposed' candidates for ONE `source`, returned strongest-first.
    Grading this batch produces BOTH labels WITHIN one source — which is exactly what breaks the (kind,source) genre
    confound that keeps the taste model dormant (a source that is all-accepts or all-rejects is predictable from its
    bucket alone). Needs spread-mode mining (drive.mine spread=True) to have surfaced the weak end first, else the
    bottom-K is just more cream. Compact rows (each raw axis surfaced; no composite score)."""
    ensure(conn)
    rows = [_as_dict(r) for r in conn.execute(
        "SELECT * FROM style_catches WHERE status='proposed' AND source=? "
        "ORDER BY COALESCE(consistency,0) DESC, frequency DESC, COALESCE(effectiveness,0) DESC, created_at DESC",
        (source,)).fetchall()]
    if len(rows) <= n:
        return [compact(d) for d in rows]
    half = n // 2
    tail = rows[-half:] if half else []                 # guard: rows[-0:] would be the WHOLE list, not empty
    return [compact(d) for d in rows[: n - half] + tail]   # strongest head + weakest tail, no overlap (len>n)


def grade(conn: sqlite3.Connection, style_id: str, verdict: str,
          note: str | None = None, ranked_at: float | None = None) -> bool:
    """Record the user's oracle verdict. `verdict`: 'accept' | 'reject'. Writes an append-only
    style_grades row (the gold set) AND sets style_catches.status. The ONLY path to
    'accepted'. Returns False if the style_id is unknown."""
    ensure(conn)
    v = (verdict or "").strip().lower()
    if v not in ("accept", "reject"):
        raise ValueError(f"verdict must be 'accept' or 'reject', got {verdict!r}")
    row = conn.execute("SELECT signature FROM style_catches WHERE style_id = ?",
                       (style_id,)).fetchone()
    if not row:
        return False
    conn.execute(
        "INSERT INTO style_grades (style_id, signature, verdict, note, ranked_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (style_id, row["signature"], v, note, ranked_at))
    conn.execute("UPDATE style_catches SET status = ? WHERE style_id = ?",
                 ("accepted" if v == "accept" else "rejected", style_id))
    return True


def accepted(conn: sqlite3.Connection, limit: int = 200) -> list[dict[str, Any]]:
    """The accepted always-on style principles (the payload that makes a session drive like the user)."""
    return list_by_status(conn, "accepted", limit)


def accept_rates(conn: sqlite3.Connection) -> dict[str, Any]:
    """v1 transparent learning aggregate: the user's historical accept-rate per (kind, source)
    bucket, straight from the gold set. Measured, explainable — the seed of the Phase-3
    ranker. Never an invented number; it's a directly-counted rate."""
    ensure(conn)
    # Latest verdict per candidate only (style_grades keeps the append-only correction history).
    rows = conn.execute(
        "SELECT c.kind AS kind, c.source AS source, g.verdict AS verdict "
        "FROM style_grades g JOIN style_catches c ON c.style_id = g.style_id "
        "WHERE g.id = (SELECT MAX(g2.id) FROM style_grades g2 WHERE g2.style_id = g.style_id)"
    ).fetchall()
    buckets: dict[str, list[int]] = {}
    for r in rows:
        key = f"{r['kind']}:{r['source']}"
        b = buckets.setdefault(key, [0, 0])  # [accepts, total]
        b[1] += 1
        if r["verdict"] == "accept":
            b[0] += 1
    return {
        "n": len(rows),
        "rates": {k: {"accept_rate": round(a / t, 3), "n": t}
                  for k, (a, t) in sorted(buckets.items())},
    }
