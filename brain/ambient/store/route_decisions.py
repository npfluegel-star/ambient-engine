"""Scoreboard for the consolidated prompt router (deploy/route-hook.py) — the reason the router is
allowed to exist.

The router replaces five parallel UserPromptSubmit hooks that injected ~700-850 tokens of competing
directives on EVERY prompt, blind to each other. Its claim is that it injects LESS and injects the RIGHT
thing. Both halves of that claim are empirical, so every fire is recorded: which route was chosen, WHY
(the heuristic reason string), how many tokens actually went out, and what the 250-token cap DROPPED.
Without the dropped column a cap is invisible — you cannot tell "nothing to say" from "the budget ate it".

`complied` starts NULL on purpose and is back-filled later by whatever measures whether the session
actually followed the directive. NULL means NOT MEASURED, which is not the same as False, and `summary()`
reports it that way rather than printing a fake 0%.

PRIVACY: the prompt text is NEVER stored — only a sha256 of it, which is enough to dedupe and to join
against an external measurement, and useless for reading back what the user typed. `record()` REFUSES any
prompt_sha that isn't a 64-char hex digest, so raw prompt text cannot be passed in by accident.

Model-free store; sqlite via the project's connection conventions (see store/db.py, store/deadends.py).
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any

#:  and  merged into  on 2026-07-30. The old two stay ACCEPTED so the 28 rows already
#: on the live scoreboard still parse — dropping them would make historical rows unreadable, and the
#: scoreboard's whole value is the history.
ROUTES = ("none", "plain", "heavy", "cub", "flower")
HEAVY_ALIASES = ("cub", "flower")


def canonical_route(route: str) -> str:
    """Read-side normalisation, so a pre-merge row groups with its post-merge equivalent."""
    r = (route or "").strip().lower()
    return "heavy" if r in HEAVY_ALIASES else r

_ENSURE = """
CREATE TABLE IF NOT EXISTS route_decisions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      TEXT,                     -- Claude Code session (joins a decision to its outcome)
    ts              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    prompt_sha      TEXT NOT NULL,            -- sha256 of the prompt; the TEXT is never stored
    route           TEXT NOT NULL,            -- none | plain | cub | flower
    reason          TEXT,                     -- the heuristic signals that picked the route
    tokens_injected INTEGER NOT NULL DEFAULT 0,
    dropped         TEXT,                     -- JSON list of blocks the 250-token cap refused
    complied        INTEGER,                  -- NULL = not yet measured; 0/1 once back-filled
    schema_v        INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_route_decisions_ts ON route_decisions(ts);
CREATE INDEX IF NOT EXISTS idx_route_decisions_route ON route_decisions(route);
"""

#: Added 2026-07-29 after the first live audit. The route alone cannot tell you WHICH blocks went out —
#: a `plain` row at 165 tokens could be dead-ends, or scouts, or the sharpen block, and there was no way
#: to know. That matters most for `sharpen`: it replaces the prompt-coach, whose entire failure was being
#: unmeasurable (2,785 firings, ~1-in-42 compliance, discovered only by reading transcripts by hand).
#: Shipping its successor without per-block visibility would repeat that mistake more cheaply.
#: `scout_dispatched` added 2026-07-29 with engine/route_mine. The scout directive rides on rows of EVERY
#: route (the user set AMBIENT_SCOUT=all), including `none` — so folding it into `complied` would have forced
#: a 0/1 verdict onto rows whose route asks for nothing, destroying the not-applicable distinction that
#: makes `complied` readable. It is also a DIFFERENT question from store/tool_recommendations, which tracks
#: whether the scout's PICKS were taken; this tracks whether the scout was dispatched at all.
_MIGRATIONS = (
    ("blocks", "ALTER TABLE route_decisions ADD COLUMN blocks TEXT"),
    ("scout_dispatched", "ALTER TABLE route_decisions ADD COLUMN scout_dispatched INTEGER"),
)

#: Routes whose injected block ASKS the session to do something, so compliance is a meaningful question.
#: `plain` injects recall (dead-ends / scout ideas) — information, not an instruction — and `none` injects
#: nothing at all. For those two, `complied` stays NULL as NOT APPLICABLE, never 0.
DIRECTIVE_ROUTES = ("cub", "flower")

_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)
    have = {r[1] for r in conn.execute("PRAGMA table_info(route_decisions)")}
    for col, ddl in _MIGRATIONS:
        if col not in have:
            conn.execute(ddl)
    conn.commit()


def sha(prompt: str | None) -> str:
    """The only sanctioned way to turn a prompt into a stored key. Hash, never keep."""
    return hashlib.sha256((prompt or "").encode("utf-8", "replace")).hexdigest()


def record(conn: sqlite3.Connection, d: dict[str, Any]) -> int:
    """Record one routing decision. Returns the row id.

    Raises ValueError on an unknown route or a prompt_sha that isn't a sha256 hex digest — the second
    check is the privacy guard: it makes "oops, passed the prompt" a loud failure, not a silent leak.
    """
    ensure(conn)
    route = (d.get("route") or "").strip().lower()
    if route not in ROUTES:
        raise ValueError(f"route must be one of {ROUTES}, got {route!r}")
    prompt_sha = (d.get("prompt_sha") or "").strip().lower()
    if not _SHA_RE.match(prompt_sha):
        raise ValueError("prompt_sha must be a sha256 hex digest — the prompt TEXT is never stored")
    dropped = d.get("dropped")
    if dropped is not None and not isinstance(dropped, str):
        dropped = json.dumps(list(dropped))
    blocks = d.get("blocks")
    if blocks is not None and not isinstance(blocks, str):
        blocks = json.dumps(list(blocks))
    cur = conn.execute(
        "INSERT INTO route_decisions (session_id, prompt_sha, route, reason, tokens_injected, dropped, "
        "blocks) VALUES (?,?,?,?,?,?,?)",
        ((d.get("session_id") or None), prompt_sha, route, (d.get("reason") or None),
         int(d.get("tokens_injected") or 0), dropped, blocks))
    conn.commit()
    return cur.lastrowid


def mark_complied(conn: sqlite3.Connection, decision_id: int, complied: bool) -> bool:
    """Back-fill the compliance verdict for one decision. False if there's no such row."""
    ensure(conn)
    cur = conn.execute("UPDATE route_decisions SET complied=? WHERE id=?",
                       (int(bool(complied)), int(decision_id)))
    conn.commit()
    return cur.rowcount > 0


def mark_scout_dispatched(conn: sqlite3.Connection, decision_id: int, dispatched: bool) -> bool:
    """Back-fill whether the tool-scout was actually dispatched for one decision. Only meaningful on rows
    whose `blocks` contained `scout`; the miner never calls it on the others. False if no such row."""
    ensure(conn)
    cur = conn.execute("UPDATE route_decisions SET scout_dispatched=? WHERE id=?",
                       (int(bool(dispatched)), int(decision_id)))
    conn.commit()
    return cur.rowcount > 0


def recent(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    ensure(conn)
    return [dict(r) for r in conn.execute(
        "SELECT * FROM route_decisions ORDER BY ts DESC, id DESC LIMIT ?", (limit,)).fetchall()]


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """Per-route counts, mean tokens injected, and compliance WHERE KNOWN.

    THREE states, never collapsed into one number (the same overstatement that had to be corrected in
    `scout-eval`): a real rate; NOT YET MEASURED (route carries a directive, nothing has judged it);
    and NOT APPLICABLE (`plain`/`none` — no directive exists to comply with). Each route row carries
    `applicable`, and the totals split `applicable` from `not_applicable`, so a reader cannot mistake an
    unjudged router — or an unjudgeable row — for a failing one.
    """
    ensure(conn)
    rows = conn.execute(
        "SELECT route, COUNT(*) n, AVG(tokens_injected) mean_tokens, "
        "       SUM(tokens_injected) total_tokens, "
        "       COUNT(complied) graded, SUM(COALESCE(complied,0)) complied "
        "FROM route_decisions GROUP BY route").fetchall()
    routes = []
    for r in rows:
        d = dict(r)
        routes.append({
            "route": d["route"],
            "n": d["n"],
            "mean_tokens": round(d["mean_tokens"] or 0.0, 1),
            "total_tokens": int(d["total_tokens"] or 0),
            "graded": d["graded"],
            "applicable": d["route"] in DIRECTIVE_ROUTES,
            "compliance": (round(d["complied"] / d["graded"], 2) if d["graded"] else None),
        })
    routes.sort(key=lambda x: -x["n"])
    total = sum(r["n"] for r in routes)
    graded = sum(r["graded"] for r in routes)
    applicable = sum(r["n"] for r in routes if r["applicable"])
    not_applicable = total - applicable
    # The scout directive, tracked separately because it rides on every route (see _MIGRATIONS).
    sc = conn.execute(
        "SELECT COUNT(*) n, COUNT(scout_dispatched) graded, SUM(COALESCE(scout_dispatched,0)) yes "
        "FROM route_decisions WHERE blocks LIKE '%\"scout\"%'").fetchone()
    scout = {"emitted": sc["n"], "graded": sc["graded"], "dispatched": int(sc["yes"] or 0),
             "rate": (round((sc["yes"] or 0) / sc["graded"], 2) if sc["graded"] else None)}
    dropped_n = conn.execute(
        "SELECT COUNT(*) FROM route_decisions WHERE dropped IS NOT NULL AND dropped NOT IN ('','[]')"
    ).fetchone()[0]
    # Per-BLOCK counts. The route tells you which branch fired; this tells you what actually went out —
    # the only way to answer "has the sharpen block ever fired?", which the route alone cannot.
    block_counts: dict[str, int] = {}
    rows_with_blocks = 0
    for (raw,) in conn.execute(
            "SELECT blocks FROM route_decisions WHERE blocks IS NOT NULL AND blocks NOT IN ('','[]')"):
        try:
            names = json.loads(raw)
        except (TypeError, ValueError):
            continue
        rows_with_blocks += 1
        for nm in names:
            block_counts[nm] = block_counts.get(nm, 0) + 1
    return {
        "total": total,
        "routes": routes,
        "graded": graded,
        "applicable": applicable,
        "not_applicable": not_applicable,
        "scout": scout,
        "not_applicable_note": (
            f"{not_applicable} decision(s) on the plain/none routes carry no directive — `complied` is "
            f"NULL there because there is nothing to comply WITH, not because it is unmeasured"),
        "blocks": dict(sorted(block_counts.items(), key=lambda kv: -kv[1])),
        "rows_with_blocks": rows_with_blocks,
        "mean_tokens": round(
            (sum(r["total_tokens"] for r in routes) / total) if total else 0.0, 1),
        "decisions_with_drops": dropped_n,
        "compliance_note": ("not yet measured" if graded == 0
                            else f"measured on {graded} of {applicable} decisions that carried a "
                                 f"directive"),
    }
