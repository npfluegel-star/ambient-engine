"""Mine tool-scout dispatches out of raw transcripts, so the scoreboard has a writer.

WHY THIS EXISTS: `store/tool_recommendations` was built and declared "the thing that makes recommending
on every prompt safe" — and shipped with nothing calling it. That is the same failure as `propose_bolder`
and `bin/flower-merge`: correct, on disk, invoked by nothing. A measurement table with no writer is
worse than no table, because it looks like the loop is closed.

The obvious alternative was to have the directive tell Claude to self-report each dispatch via a CLI
call. That was rejected for the reason this whole stack keeps re-learning: **a step that depends on the
session remembering to do it will not happen.** The prompt-coach asked on 2,785 prompts and got
compliance 1 time in 42. So this reads the raw JSONL instead — the transcript is the authoritative
record and it cannot forget.

It is also read-at-report-time rather than a new hook. There is no latency budget left on the prompt
path (the router is already there, and a scout dispatch is seconds), and mining is idempotent, so doing
it when someone actually looks at the numbers costs nothing and stays current.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from ambient.store import tool_recommendations as tr

PROJECTS = Path.home() / ".claude" / "projects"

#: The scout's contract: `TOOLS: <n>` then one numbered line per pick. Matching the FORMAT rather than
#: the prose keeps this working when the agent's wording is edited (and it will be).
_TOOLS_HEADER = re.compile(r"^\s*TOOLS:\s*(\d+)\s*$", re.M)

#: DELIBERATELY TOLERANT. The first live dispatch emitted `1. /ambient [light] — …` where the contract
#: asks for `[kind/cost]`, and the strict pattern parsed 0 picks out of a `TOOLS: 3` reply — recording a
#: `(none)` row. That is the corrupting direction: it under-counts real recommendations AND inflates the
#: honest-no-pick rate, so the scoreboard would hide exactly the problem it exists to reveal.
#: An LLM will drift from any format; the parser absorbs the drift and `parse_scout_output` raises the
#: mismatch loudly rather than laundering it into a no-pick.
#: Accepts: `1. name [skill/light] —`, `1. /name [light] —`, `1. `name` MCP [light]`, `1. name —`.
_PICK = re.compile(
    r"^\s*(\d+)\.\s*`?/?([\w:.\-+]+)`?"                    # rank + the tool name (leading / ok)
    r"(?:\s+MCP)?"                                            # an "MCP" suffix the scout may add
    r"\s*(?:\[\s*(?:([a-z]+)\s*/\s*)?([a-z]+)\s*\])?",      # [kind/cost] or [cost] or nothing
    re.M | re.I)
_WHY = re.compile(r"^\s*why:\s*(.+?)\s*$", re.M)

#: What a bare name implies when the scout omits the kind.
_COSTS = {"light", "medium", "heavy"}

#: How the scout is reached. Anything else is not a scout dispatch.
_SCOUT_AGENT = "tool-scout"

#: The tool that dispatches a subagent. Measured against a real transcript: this harness records it as
#: `Agent`, and the miner originally looked only for `Task` — so it found ZERO of four real dispatches
#: while the transcript plainly contained them. Accept both rather than hardcode one harness's name.
_DISPATCH_TOOLS = ("Agent", "Task")


def _content_blocks(msg: dict) -> Iterable[Any]:
    body = msg.get("message") or msg
    content = body.get("content")
    if isinstance(content, list):
        yield from content
    elif isinstance(content, str):
        yield {"type": "text", "text": content}


def _result_text(block: dict) -> str:
    c = block.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "\n".join(b.get("text", "") for b in c if isinstance(b, dict))
    return ""


def parse_scout_output(text: str) -> list[dict[str, Any]]:
    """A scout's reply -> its picks. `TOOLS: 0` returns a single `(none)` row, deliberately.

    The no-pick row is not noise: "the scout ran and honestly found nothing" is the observation that
    keeps a bias-to-tools recommender's used-rate readable. Dropping it would make every dispatch look
    like it found something.
    """
    m = _TOOLS_HEADER.search(text or "")
    if not m:
        return []
    claimed = int(m.group(1))
    whys = _WHY.findall(text)
    picks: list[dict[str, Any]] = []
    for i, (rank, name, kind, tail) in enumerate(_PICK.findall(text)):
        # `[light]` puts the cost in the kind slot; `[skill/light]` fills both. Sort it out here rather
        # than demanding the scout be pedantic.
        k = (kind or "").lower()
        if not k and (tail or "").lower() not in _COSTS:
            k = (tail or "").lower()
        if k in _COSTS:
            k = ""
        if not k:
            k = "command" if name.startswith("/") or "/" + name in text else "skill"
        picks.append({"tool": name.lstrip("/"), "kind": k, "rank": int(rank),
                      "reason": (whys[i].strip()[:400] if i < len(whys) else None)})

    if claimed > 0 and not picks:
        # The header is the scout's own count, so header-says-N-and-we-parsed-zero is a PARSE FAILURE.
        # Recording it as a no-pick would silently under-count and inflate the no-pick rate; recording
        # it as its own thing makes the drift visible in `scout-eval` instead.
        return [{"tool": "(unparsed)", "kind": "none", "rank": 0,
                 "reason": f"scout claimed {claimed} pick(s) but the output did not parse — "
                           f"format drift, fix the parser or the agent contract"}]
    if not picks:
        return [{"tool": "(none)", "kind": "none", "rank": 0,
                 "reason": (whys[0].strip()[:400] if whys else None)}]
    return picks


def _sessions(limit: int) -> list[Path]:
    if not PROJECTS.exists():
        return []
    return sorted(PROJECTS.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]


def mine_session(conn: sqlite3.Connection, path: Path) -> dict[str, int]:
    """Record every tool-scout dispatch in one transcript, and back-fill whether picks were TAKEN.

    Uptake is judged from what the session did AFTER the scout answered: a `Skill` call, a matching
    `Task` subagent_type, a slash command typed, or an `mcp__<name>__*` call. That is the only honest
    measure — asking the session whether it complied is asking the thing being measured.
    """
    recorded = graded = 0
    session_id = path.stem
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"recorded": 0, "graded": 0}

    scout_ids: dict[str, str] = {}          # tool_use_id -> the request the scout was given
    # Subagent token usage rides on the assistant messages inside the sidechain, so it is not always
    # recoverable from the parent transcript. Report None rather than 0 when it isn't — a false zero
    # reads as "this was free", which is the single most misleading thing a cost column can say.
    tokens: int | None = None
    replies: list[tuple[int, str, str]] = []  # (line_no, request, scout reply text)
    used_after: list[tuple[int, str]] = []    # (line_no, an invocation token seen in the transcript)

    for n, raw in enumerate(lines):
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        for b in _content_blocks(msg):
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "tool_use":
                name, inp = b.get("name"), (b.get("input") or {})
                if name in _DISPATCH_TOOLS and inp.get("subagent_type") == _SCOUT_AGENT:
                    scout_ids[b.get("id")] = (inp.get("prompt") or "")
                elif name == "Skill" and inp.get("skill"):
                    used_after.append((n, str(inp["skill"])))
                elif name in _DISPATCH_TOOLS and inp.get("subagent_type"):
                    used_after.append((n, str(inp["subagent_type"])))
                elif isinstance(name, str) and name.startswith("mcp__"):
                    used_after.append((n, name.split("__")[1]))
            elif t == "tool_result" and b.get("tool_use_id") in scout_ids:
                replies.append((n, scout_ids[b["tool_use_id"]], _result_text(b)))
        u = (msg.get("message") or {}).get("usage") or {}
        if u.get("output_tokens") and scout_ids:
            tokens = (tokens or 0) + int(u["output_tokens"])

    for line_no, request, reply in replies:
        picks = parse_scout_output(reply)
        if not picks:
            continue
        sha = tr.sha(request)
        rows = [{**p, "session_id": session_id, "prompt_sha": sha, "scout_tokens": tokens}
                for p in picks]
        recorded += tr.record(conn, rows)
        for p in picks:
            if p["tool"] == "(none)":
                continue
            # "used" = the tool shows up in the transcript AFTER the scout answered. Before doesn't
            # count: the session was already doing it, and crediting that would inflate the rate.
            hit = any(ln > line_no and (tok == p["tool"] or tok.endswith(":" + p["tool"]))
                      for ln, tok in used_after)
            graded += tr.mark_used(conn, sha, p["tool"], used=hit)
    return {"recorded": recorded, "graded": graded}


def mine(conn: sqlite3.Connection, limit: int = 60) -> dict[str, int]:
    """Mine the most recent `limit` transcripts. Idempotent: `record` is keyed on the prompt sha and
    `mark_used` only ever fills a NULL, so re-running cannot double-count or re-grade."""
    tr.ensure(conn)
    seen = {r[0] for r in conn.execute("SELECT DISTINCT prompt_sha FROM tool_recommendations")}
    total = {"sessions": 0, "recorded": 0, "graded": 0, "skipped_already_recorded": 0}
    for path in _sessions(limit):
        before = len(seen)
        got = mine_session(conn, path)
        total["sessions"] += 1
        total["recorded"] += got["recorded"]
        total["graded"] += got["graded"]
        seen |= {r[0] for r in conn.execute("SELECT DISTINCT prompt_sha FROM tool_recommendations")}
        if len(seen) == before and got["recorded"] == 0:
            total["skipped_already_recorded"] += 1
    return total
