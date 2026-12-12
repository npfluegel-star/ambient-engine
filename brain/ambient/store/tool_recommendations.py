"""Scoreboard for the tool-scout — the thing that makes recommending aggressively safe.

The scout is deliberately biased toward tool use and fires on EVERY prompt. That is the right call
given the failure it exists to fix (62% of installed tools never invoked once, and a colleague does not
know a tool exists to forget it) — but an aggressive recommender with no feedback loop is exactly the
`violations-surface` failure at several hundred times the cost: that hook fired 619 times telling the user
to run a command that did not exist, and nothing noticed because nothing was counted.

So every recommendation is recorded, and whether it was TAKEN is back-filled. That gives the one signal
that matters: a tool recommended twenty times and never used is a bad recommendation, and it can be
demoted from evidence rather than from opinion.

`used` starts NULL — NOT 0. NULL means "not yet measured", which is a different claim from "declined",
and `summary()` reports it that way rather than printing a fake 0%.

PRIVACY: the prompt TEXT is never stored, only a sha256, exactly as in route_decisions. `record()`
refuses anything that is not a 64-char hex digest so "oops, passed the prompt" is a loud failure rather
than a silent leak.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any

KINDS = ("skill", "command", "agent", "mcp", "none")

_ENSURE = """
CREATE TABLE IF NOT EXISTS tool_recommendations (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    TEXT,
    ts            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    prompt_sha    TEXT NOT NULL,   -- sha256 of the prompt; the TEXT is never stored
    tool          TEXT NOT NULL,   -- the recommended tool's name, or '(none)' for an honest no-pick
    kind          TEXT,            -- skill | command | agent | mcp | none
    rank          INTEGER,         -- 1 = the scout's first choice
    reason        TEXT,            -- the scout's one-line "why this beats the alternative"
    used          INTEGER,         -- NULL = not yet measured; 1 = invoked; 0 = declined
    declined_why  TEXT,            -- the session's one-line reason, when it declined
    scout_tokens  INTEGER          -- what this dispatch cost, so the bill is visible not inferred
);
CREATE INDEX IF NOT EXISTS idx_tool_rec_ts ON tool_recommendations(ts);
CREATE INDEX IF NOT EXISTS idx_tool_rec_tool ON tool_recommendations(tool);
CREATE INDEX IF NOT EXISTS idx_tool_rec_sha ON tool_recommendations(prompt_sha);
-- IDEMPOTENCY, structural rather than the caller's problem. `scout-eval` mines transcripts on every
-- run, so without this, reading the report twice would double every count — a silently corrupting bug
-- that a test caught. (prompt_sha, tool) IS the identity of a recommendation: the same tool suggested
-- for the same prompt is the same event, however many times it is re-mined.
-- Keyed on (session_id, prompt_sha, tool), NOT (prompt_sha, tool). The narrower key was idempotent
-- but LOSSY as a counter: two different sessions given an identical prompt collapsed to one row, so the
-- second dispatch was silently dropped and `dispatches` undercounted over time. Session is part of a
-- recommendation's identity — the same advice given twice IS two events.
CREATE UNIQUE INDEX IF NOT EXISTS uq_tool_rec
    ON tool_recommendations(COALESCE(session_id,''), prompt_sha, tool);
"""

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")

#: A scout that recommends a tool this many times without it ever being taken is making a bad
#: recommendation. Not a hard block — a reported signal, so pruning is evidence-led.
DEMOTE_AFTER_UNUSED = 8


def ensure(conn: sqlite3.Connection) -> None:
    # Drop the superseded (prompt_sha, tool) index before creating the session-scoped one; a
    # CREATE IF NOT EXISTS with the same NAME is a no-op, so the old definition would otherwise persist.
    try:
        cols = conn.execute("SELECT sql FROM sqlite_master WHERE name='uq_tool_rec'").fetchone()
        if cols and "session_id" not in (cols[0] or ""):
            conn.execute("DROP INDEX uq_tool_rec")
    except sqlite3.Error:
        pass
    conn.executescript(_ENSURE)
    conn.commit()


def sha(prompt: str | None) -> str:
    """The only sanctioned way to turn a prompt into a stored key. Hash, never keep."""
    return hashlib.sha256((prompt or "").encode("utf-8", "replace")).hexdigest()


def record(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    """Record one scout dispatch — every pick it made, in rank order. Returns rows written.

    Re-recording the same (prompt_sha, tool) is a no-op, so mining is safely repeatable; the return
    value counts rows ACTUALLY inserted.

    An empty `rows` is meaningful and IS recorded, as a single `(none)` row: "the scout ran and honestly
    found nothing" is the observation that stops a bias-to-tools recommender from looking like it always
    finds something. Losing it would make the used-rate unreadable.
    """
    ensure(conn)
    if not rows:
        return 0
    n = 0
    for r in rows:
        prompt_sha = (r.get("prompt_sha") or "").strip().lower()
        if not _SHA_RE.match(prompt_sha):
            raise ValueError("prompt_sha must be a sha256 hex digest — the prompt TEXT is never stored")
        kind = (r.get("kind") or "none").strip().lower()
        if kind not in KINDS:
            kind = "none"
        cur = conn.execute(
            "INSERT OR IGNORE INTO tool_recommendations "
            "(session_id, prompt_sha, tool, kind, rank, reason, scout_tokens) VALUES (?,?,?,?,?,?,?)",
            ((r.get("session_id") or None), prompt_sha, (r.get("tool") or "(none)"), kind,
             int(r.get("rank") or 0), (r.get("reason") or None),
             int(r["scout_tokens"]) if r.get("scout_tokens") is not None else None))
        n += cur.rowcount          # 0 when the unique index rejected a re-mine
    conn.commit()
    return n


def mark_used(conn: sqlite3.Connection, prompt_sha: str, tool: str, *,
              used: bool, declined_why: str | None = None) -> int:
    """Back-fill whether a recommendation was taken. Returns rows updated."""
    ensure(conn)
    cur = conn.execute(
        "UPDATE tool_recommendations SET used=?, declined_why=? "
        "WHERE prompt_sha=? AND tool=? AND used IS NULL",
        (int(bool(used)), declined_why, prompt_sha, tool))
    conn.commit()
    return cur.rowcount


def summary(conn: sqlite3.Connection, limit: int = 25) -> dict[str, Any]:
    """Per-tool recommended-vs-used, the honest no-pick rate, and what it cost.

    `used_rate` is None where nothing has been graded — an unmeasured recommender must not read as a
    failing one, the same rule route_decisions.summary() follows for compliance.
    """
    ensure(conn)
    rows = conn.execute(
        "SELECT tool, kind, COUNT(*) n, COUNT(used) graded, SUM(COALESCE(used,0)) used "
        "FROM tool_recommendations GROUP BY tool, kind ORDER BY n DESC LIMIT ?", (limit,)).fetchall()
    tools = []
    for r in rows:
        d = dict(r)
        tools.append({
            "tool": d["tool"], "kind": d["kind"], "recommended": d["n"], "graded": d["graded"],
            "used": d["used"], "used_rate": (round(d["used"] / d["graded"], 2) if d["graded"] else None),
            # `used=0` is INFERRED absence (the tool never appeared later in the transcript), not an
            # observed decline — the directive asks for a one-line reason and none was given. Saying
            # "declined 0%" would claim evidence we do not have, which is the same overstatement as a
            # false-zero cost column.
            "not_taken_is_inferred": bool(d["graded"] and not d["used"]),
            # A demotion candidate is graded-and-never-taken, not merely unmeasured.
            "demote": bool(d["graded"] >= DEMOTE_AFTER_UNUSED and not d["used"]),
        })

    total = conn.execute("SELECT COUNT(*) FROM tool_recommendations").fetchone()[0]
    dispatches = conn.execute(
        "SELECT COUNT(DISTINCT prompt_sha) FROM tool_recommendations").fetchone()[0]
    no_pick = conn.execute(
        "SELECT COUNT(DISTINCT prompt_sha) FROM tool_recommendations WHERE tool='(none)'").fetchone()[0]
    graded = conn.execute("SELECT COUNT(used) FROM tool_recommendations").fetchone()[0]
    cost = conn.execute(
        "SELECT COALESCE(SUM(scout_tokens),0) FROM ("
        "  SELECT prompt_sha, MAX(scout_tokens) scout_tokens FROM tool_recommendations "
        "  GROUP BY prompt_sha)").fetchone()[0]
    per_day = [dict(r) for r in conn.execute(
        "SELECT substr(ts,1,10) day, COUNT(DISTINCT prompt_sha) dispatches, "
        "       COALESCE(SUM(scout_tokens),0) tokens "
        "FROM tool_recommendations GROUP BY day ORDER BY day DESC LIMIT 14").fetchall()]

    return {
        "recommendations": total,
        "dispatches": dispatches,
        "no_pick_dispatches": no_pick,
        # The number that tells you whether a bias-to-tools scout is being honest.
        "no_pick_rate": (round(no_pick / dispatches, 2) if dispatches else None),
        "graded": graded,
        "tools": tools,
        "scout_tokens_total": int(cost or 0),
        "per_day": per_day,
        "note": ("not yet measured — nothing has been graded, so a 0% used-rate would be a fiction"
                 if graded == 0 else f"measured on {graded} of {total} recommendations"),
    }


def as_json(conn: sqlite3.Connection) -> str:
    return json.dumps(summary(conn), indent=2)
