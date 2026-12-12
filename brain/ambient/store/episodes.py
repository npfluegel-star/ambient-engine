"""drive_episodes — the user's judgment history as (situation → next-drive) decision episodes.

The foundation of Next-Drive: the rich corpus the predictor retrieves over. A decision point is a place
in a transcript where the AI did something and the user then chose what to do next. Each episode is grounded
in his VERBATIM next prompt; `principle` is inferred (flagged as inference, never presented as fact).

Two enrichment engines write here, tagged by `source`:
  * 'claude' — high-fidelity (the /drive-extract command + weekly rebuild). Authoritative: a claude row
    UPSERTS (refreshes) on its dedup_key.
  * 'qwen'   — local incremental upkeep. Fills gaps only: INSERT OR IGNORE, never overwrites a claude row.
Dedup key = (session_id, ts, first ~120 chars of user_action) so the two passes never double a point.
Model-free store; the enrichment LLM lives in judgment/extract.py + the MCP writer.
"""

from __future__ import annotations

import hashlib
import sqlite3
from typing import Any

# The fixed next-drive taxonomy (what the user did next, at the decision point).
ACTION_CLASSES = (
    "continue", "correct", "commit", "reproduce", "review", "fan_out", "next_subtask",
    "redline", "rebuild", "pivot", "verify", "approve", "question",
)
SOURCES = ("claude", "qwen")

_ENSURE = """
CREATE TABLE IF NOT EXISTS drive_episodes (
    id            INTEGER PRIMARY KEY,
    ts            TEXT,                      -- timestamp of the decision point (the user's prompt)
    session_id    TEXT,
    situation     TEXT,                      -- what was going on (summary of the prior assistant turn)
    prior_action  TEXT,                      -- the prior assistant action (text + tool names), raw-ish
    user_action   TEXT NOT NULL,             -- his VERBATIM next prompt (the ground truth / the label)
    action_class  TEXT,                      -- one of ACTION_CLASSES
    principle     TEXT,                      -- INFERRED "why" (flagged inference, never fact)
    flagged       INTEGER NOT NULL DEFAULT 0, -- did the prior turn fire the redline gate (⚠)? (Stage 2b)
    source        TEXT NOT NULL DEFAULT 'qwen',
    dedup_key     TEXT UNIQUE,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    schema_v      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_drive_episodes_session ON drive_episodes(session_id);
CREATE INDEX IF NOT EXISTS idx_drive_episodes_class   ON drive_episodes(action_class);
CREATE INDEX IF NOT EXISTS idx_drive_episodes_source  ON drive_episodes(source);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def dedup_key(session_id: str | None, ts: str | None, user_action: str) -> str:
    norm = f"{session_id or ''}::{ts or ''}::{' '.join((user_action or '').split())[:120].lower()}"
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def has_flag(text: str | None) -> bool:
    """Did an assistant turn fire the redline (floor) gate? Detect the ⚠ marker paired with EITHER canonical
    wording — the Stop hook (deploy/redline-gate-hook.py) emits '⚠ … redline this'; the `redline_context` MCP
    surface (mcp/server.py) emits '⚠ … push back on this'. Matching both avoids silently mining real fires as
    flagged=0, which would deflate gate_eval's precision/recall while it looks populated (Stage 2b)."""
    t = (text or "").lower()
    return "⚠" in t and ("redline" in t or "push back on this" in t)


def embed_text(ep: dict[str, Any]) -> str:
    """The text used for retrieval — the SITUATION side (so we retrieve by 'what's happening now'
    and the payload is what the user did). Falls back to the prior action, then the prompt."""
    return (ep.get("situation") or ep.get("prior_action") or ep.get("user_action") or "").strip()


def record(conn: sqlite3.Connection, ep: dict[str, Any]) -> int | None:
    """Insert/refresh one episode. `user_action` required; `source` in SOURCES. A 'claude' row UPSERTS
    (authoritative refresh); a 'qwen' row is INSERT-OR-IGNORE (never overwrites a claude row). Returns
    the rowid written, or None if a qwen row was ignored (dup already present)."""
    ensure(conn)
    user_action = (ep.get("user_action") or "").strip()
    if not user_action:
        raise ValueError("user_action (the user's verbatim next prompt) is required")
    source = ep.get("source", "qwen")
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}, got {source!r}")
    ac = ep.get("action_class")
    if ac is not None and ac not in ACTION_CLASSES:
        raise ValueError(f"action_class must be one of {ACTION_CLASSES}, got {ac!r}")
    key = dedup_key(ep.get("session_id"), ep.get("ts"), user_action)
    flagged = int(ep.get("flagged")) if ep.get("flagged") is not None else int(has_flag(ep.get("prior_action")))
    row = {
        "ts": ep.get("ts"), "session_id": ep.get("session_id"),
        "situation": ep.get("situation"), "prior_action": ep.get("prior_action"),
        "user_action": user_action, "action_class": ac, "principle": ep.get("principle"),
        "flagged": flagged, "source": source, "dedup_key": key,
    }
    cols = ("ts, session_id, situation, prior_action, user_action, action_class, principle, "
            "flagged, source, dedup_key")
    ph = (":ts, :session_id, :situation, :prior_action, :user_action, :action_class, :principle, "
          ":flagged, :source, :dedup_key")
    if source == "claude":
        # authoritative: overwrite any existing row for this decision point (weekly rebuild refresh)
        existing = conn.execute("SELECT id FROM drive_episodes WHERE dedup_key = ?", (key,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE drive_episodes SET ts=:ts, session_id=:session_id, situation=:situation, "
                "prior_action=:prior_action, user_action=:user_action, action_class=:action_class, "
                "principle=:principle, flagged=:flagged, source='claude' WHERE dedup_key=:dedup_key", row)
            return existing["id"]
        cur = conn.execute(f"INSERT INTO drive_episodes ({cols}) VALUES ({ph})", row)
        return cur.lastrowid
    # qwen: fill gaps only, never clobber a claude row
    cur = conn.execute(f"INSERT OR IGNORE INTO drive_episodes ({cols}) VALUES ({ph})", row)
    return cur.lastrowid if cur.rowcount else None


def _as_dict(r: sqlite3.Row) -> dict[str, Any]:
    return dict(r)


def all_episodes(conn: sqlite3.Connection, limit: int = 100000) -> list[dict[str, Any]]:
    ensure(conn)
    return [_as_dict(r) for r in conn.execute(
        "SELECT * FROM drive_episodes ORDER BY id LIMIT ?", (limit,)).fetchall()]


def sample(conn: sqlite3.Connection, n: int = 30, source: str | None = None) -> list[dict[str, Any]]:
    ensure(conn)
    if source:
        rows = conn.execute("SELECT * FROM drive_episodes WHERE source = ? ORDER BY id DESC LIMIT ?",
                            (source, n)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM drive_episodes ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    return [_as_dict(r) for r in rows]


def known_keys(conn: sqlite3.Connection) -> set[str]:
    """Dedup keys already present (any source) — the qwen walker skips these to stay incremental."""
    ensure(conn)
    return {r[0] for r in conn.execute("SELECT dedup_key FROM drive_episodes").fetchall()}


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ensure(conn)
    total = conn.execute("SELECT COUNT(*) c FROM drive_episodes").fetchone()["c"]
    by_source = {r["source"]: r["c"] for r in conn.execute(
        "SELECT source, COUNT(*) c FROM drive_episodes GROUP BY source").fetchall()}
    by_class = {r["action_class"]: r["c"] for r in conn.execute(
        "SELECT action_class, COUNT(*) c FROM drive_episodes GROUP BY action_class").fetchall()}
    sessions = conn.execute("SELECT COUNT(DISTINCT session_id) c FROM drive_episodes").fetchone()["c"]
    return {"total": total, "sessions": sessions, "by_source": by_source, "by_class": by_class}
