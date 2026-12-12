"""Judgment repository: persist + read the user's judgment-at-decision-points corpus.

Model-free. Capture-only in this phase — nothing here acts on a judgment; it's the reviewable
"how the user thinks" asset. `in_moment` rows (from the interactive session, which understood the
moment) are high-trust; `mined` rows (deterministic backfill) are candidates. Dedup on `dedup_key`
so a mined candidate can't double a moment already captured in-moment.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

KINDS = ("correction", "taste", "structure", "rebuild")

_ENSURE = """
CREATE TABLE IF NOT EXISTS judgments (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    session_id  TEXT,
    project     TEXT,
    kind        TEXT NOT NULL,
    context     TEXT,
    steer       TEXT NOT NULL,
    "change"    TEXT,
    -- Track A structured decision record (auto-draft + batch-certify):
    rejected    TEXT,                            -- the approach the user steered AWAY from
    why         TEXT,                            -- his reasoning (the gold signal)
    status      TEXT NOT NULL DEFAULT 'drafted', -- drafted | certified | discarded
    certified_at TEXT,
    provenance  TEXT NOT NULL DEFAULT 'in_moment',
    confidence  REAL NOT NULL DEFAULT 1.0,
    tags        TEXT,
    dedup_key   TEXT UNIQUE,
    schema_v    INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_judgments_kind    ON judgments(kind);
CREATE INDEX IF NOT EXISTS idx_judgments_session ON judgments(session_id);
CREATE INDEX IF NOT EXISTS idx_judgments_ts      ON judgments(ts);
"""

_INSERT = """
INSERT OR IGNORE INTO judgments
    (session_id, project, kind, context, steer, "change", provenance, confidence, tags, dedup_key)
VALUES
    (:session_id, :project, :kind, :context, :steer, :change, :provenance, :confidence, :tags, :dedup_key)
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def insert(conn: sqlite3.Connection, judgment: dict[str, Any]) -> int | None:
    """Insert one judgment moment. `kind` in KINDS, `steer` required. Dedups on `dedup_key`
    (auto-derived if absent). Returns the new rowid, or None if deduped/invalid."""
    ensure(conn)
    kind = (judgment.get("kind") or "").strip().lower()
    steer = (judgment.get("steer") or "").strip()
    if kind not in KINDS or not steer:
        raise ValueError(f"kind must be one of {KINDS} and steer non-empty; got kind={kind!r}")
    provenance = judgment.get("provenance", "in_moment")
    tags = judgment.get("tags")
    row = {
        "session_id": judgment.get("session_id"),
        "project": judgment.get("project"),
        "kind": kind,
        "context": judgment.get("context"),
        "steer": steer,
        "change": judgment.get("change"),
        "provenance": provenance,
        "confidence": float(judgment.get("confidence", 1.0 if provenance == "in_moment" else 0.5)),
        "tags": tags if isinstance(tags, str) else (json.dumps(tags) if tags else None),
        # dedup_key is used ONLY by mining (idempotency). in_moment captures pass none → always
        # inserted (multiple NULLs are distinct under SQLite UNIQUE) so a real high-trust judgment
        # is NEVER silently dropped by a coarse collision.
        "dedup_key": judgment.get("dedup_key"),
    }
    cur = conn.execute(_INSERT, row)
    return cur.lastrowid if cur.rowcount else None


_DRAFT_INSERT = """
INSERT OR IGNORE INTO judgments
    (session_id, project, kind, context, steer, rejected, why, provenance, status,
     confidence, dedup_key)
VALUES
    (:session_id, :project, :kind, :context, :steer, :rejected, :why, 'drafted', 'drafted',
     1.0, :dedup_key)
"""


def draft(conn: sqlite3.Connection, rec: dict[str, Any]) -> int | None:
    """Draft a STRUCTURED decision record (Track A): the interactive session reconstructs the moment
    — situation, the approach steered AWAY from, the chosen steer, and why. Lands in the `drafted`
    queue for the user to certify (batch review); only certified records are the clean taste oracle. This
    is the replacement for the raw-prompt capture — kind in KINDS, chosen (steer) required."""
    ensure(conn)
    kind = (rec.get("kind") or "").strip().lower()
    chosen = (rec.get("chosen") or rec.get("steer") or "").strip()
    if kind not in KINDS or not chosen:
        raise ValueError(f"kind must be one of {KINDS} and chosen non-empty; got kind={kind!r}")
    situation = (rec.get("situation") or rec.get("context") or "").strip()
    row = {
        "session_id": rec.get("session_id"), "project": rec.get("project"), "kind": kind,
        "context": situation or None, "steer": chosen,
        "rejected": (rec.get("rejected") or "").strip() or None,
        "why": (rec.get("why") or "").strip() or None,
        # dedup a re-draft of the same moment in the same session (chosen+rejected signature)
        "dedup_key": f"draft::{rec.get('session_id') or ''}::"
                     f"{' '.join(chosen.split())[:60].lower()}::"
                     f"{' '.join((rec.get('rejected') or '').split())[:40].lower()}",
    }
    cur = conn.execute(_DRAFT_INSERT, row)
    return cur.lastrowid if cur.rowcount else None


def list_drafts(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    """The certify queue — structured drafts awaiting the user's verdict (legacy mined rows excluded)."""
    ensure(conn)
    return [_as_dict(r) for r in conn.execute(
        "SELECT * FROM judgments WHERE provenance = 'drafted' AND status = 'drafted' "
        "ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()]


def certify(conn: sqlite3.Connection, judgment_id: int, verdict: str,
            edits: dict[str, Any] | None = None) -> bool:
    """The user's verdict on a drafted record: 'certify' (→ clean oracle) or 'discard'. Optionally apply
    field edits (context/steer/rejected/why) at certification. The ONLY path to status='certified'."""
    ensure(conn)
    status = "certified" if verdict == "certify" else "discarded"
    sets, params = ["status = ?", "certified_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')"], [status]
    for col in ("context", "steer", "rejected", "why"):
        if edits and edits.get(col) is not None:
            sets.append(f'"{col}" = ?' if col == "change" else f"{col} = ?")
            params.append(str(edits[col]))
    params.append(judgment_id)
    cur = conn.execute(
        f"UPDATE judgments SET {', '.join(sets)} WHERE id = ? AND provenance = 'drafted'", params)
    conn.commit()
    return cur.rowcount > 0


def certified(conn: sqlite3.Connection, limit: int = 500) -> list[dict[str, Any]]:
    """The CLEAN taste oracle — structured records the user certified. What models may eventually train on."""
    ensure(conn)
    return [_as_dict(r) for r in conn.execute(
        "SELECT * FROM judgments WHERE provenance = 'drafted' AND status = 'certified' "
        "ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()]


def content_sig(session_id, kind, steer) -> str:
    """Content signature of a moment — same kind of steer in the same session (first ~80 chars).
    Mining uses this to avoid re-inserting the same transcript prompt AND to avoid doubling a
    moment already captured in-moment. It is NOT used to dedup in-moment captures."""
    return f"{session_id or ''}::{kind}::{' '.join((steer or '').split())[:80].lower()}"


def _as_dict(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    if d.get("tags"):
        try:
            d["tags"] = json.loads(d["tags"])
        except (TypeError, ValueError):
            pass
    return d


def list(conn: sqlite3.Connection, kind: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    ensure(conn)
    if kind:
        rows = conn.execute("SELECT * FROM judgments WHERE kind = ? ORDER BY ts DESC LIMIT ?",
                            (kind, limit)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM judgments ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
    return [_as_dict(r) for r in rows]


def by_kind(conn: sqlite3.Connection) -> dict[str, int]:
    ensure(conn)
    return {r["kind"]: r["c"] for r in conn.execute(
        "SELECT kind, COUNT(*) c FROM judgments GROUP BY kind").fetchall()}


def recent(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    return list(conn, kind=None, limit=limit)


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure(conn)
    total = conn.execute("SELECT COUNT(*) c FROM judgments").fetchone()["c"]
    prov = {r["provenance"]: r["c"] for r in conn.execute(
        "SELECT provenance, COUNT(*) c FROM judgments GROUP BY provenance").fetchall()}
    return {"total": total, "by_kind": by_kind(conn), "by_provenance": prov}


def known_content_sigs(conn: sqlite3.Connection) -> set[str]:
    """Content signatures of ALL existing judgments (any provenance) — mining skips a candidate
    whose signature already exists, so it neither re-inserts on repeat runs nor doubles a moment
    already captured in-moment."""
    ensure(conn)
    return {content_sig(r["session_id"], r["kind"], r["steer"])
            for r in conn.execute("SELECT session_id, kind, steer FROM judgments").fetchall()}
