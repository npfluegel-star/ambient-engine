"""Back-fill `route_decisions.complied` from raw transcripts — the router's missing writer.

WHY THIS EXISTS: `store/route_decisions` shipped with a `complied` column and a `mark_complied()`
function that NOTHING called. So the router — which injects on every prompt — had never once measured
whether its directives were followed: 128 rows, `complied` NULL on all of them. `route-eval` was honest
about it ("not yet measured"), but an unmeasured injector is exactly the prompt-coach's failure mode
(2,785 firings, ~1-in-42 compliance, discovered only by hand-reading transcripts months later).

It follows engine/scout_mine.py, deliberately:

* **Read the raw JSONL, don't ask the session.** A step that depends on the session remembering to
  self-report will not happen. The transcript cannot forget.
* **Only what happened AFTER the directive counts.** Crediting earlier activity would manufacture
  compliance out of work that was already underway.
* **Idempotent.** Every write is an `UPDATE ... WHERE id=?` on a row the router already inserted, so
  re-mining cannot duplicate anything (scout_mine needed a UNIQUE index because it INSERTs; this one
  doesn't). The counters returned report only values that actually CHANGED, so a second run reports 0.
* **`Agent`, not `Task`.** This harness records subagent dispatch as `Agent`; scout_mine's hardcoded
  `Task` found ZERO of four real dispatches. Both names are accepted here.

WHAT "COMPLIED" MEANS, per route — and what it deliberately does NOT mean:

    cub     -> the session took the cub path: a `Skill` call for a cub skill, a `/cub*` command, a
               cub:* subagent dispatch, or the `cub` CLI in a Bash command.
    flower  -> `start_run` / `flower_tick` (MCP), a `/flower` command, or 2+ concurrent subagent
               dispatches (the flower's actual shape). tool-scout dispatches are excluded from that
               count — those belong to the scout directive, not this one.
    plain   -> NULL. FOREVER. There is no directive to comply with: `plain` injects recall (dead-ends /
    none       scout ideas), which is information, not an instruction, and `none` injects nothing at all.
               NULL here means NOT APPLICABLE, not un-measured, and `summary()` says which is which.
               Writing 0 for these rows would be a fabricated verdict on a question never asked.

The scout directive is measured SEPARATELY, in its own column (`scout_dispatched`), because it rides on
rows of every route including `none` — folding it into `complied` would have destroyed the not-applicable
distinction above. It is also a different question from `tool_recommendations`, which tracks whether the
scout's PICKS were taken; this tracks whether the scout was ever dispatched at all.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from ambient.store import route_decisions as rd

PROJECTS = Path.home() / ".claude" / "projects"

#: Both dispatch-tool names. See the module docstring: assuming one cost scout_mine four real dispatches.
_DISPATCH_TOOLS = ("Agent", "Task")

#: The routes that actually ASK for something. Everything else is not-applicable, never False.
MEASURABLE_ROUTES = ("cub", "flower")

_SCOUT_AGENT = "tool-scout"

#: A slash command appears in the transcript as `<command-name>/foo</command-name>` (verified against a
#: live transcript: `<command-name>/compact</command-name>`), not as bare prose. Matching the marker
#: rather than the string "/cub" keeps an assistant merely TALKING about `/cub-do` from counting as doing
#: it — the single easiest way to inflate a compliance rate.
_COMMAND = re.compile(r"<command-name>\s*/?([\w:.\-]+)", re.I)

#: The cub CLI, and only its JOB-DRIVING verbs. Two narrowings, both measured:
#: 1. It must be a command, not a word in a path — `ls ~/cub-notes` is not compliance.
#: 2. It must DRIVE work. The first live mine graded a cub route as complied because the session ran
#:    `cub doctor` and `cub review-next` — it happened to be AUDITING cub, not driving the task through
#:    the cub loop. That produced a 100%-of-1 compliance rate that was simply false, which is the exact
#:    overstatement `scout-eval` had to be corrected for. `doctor`, `review-next`, `metrics` and `status`
#:    are deliberately absent: inspecting cub is not using it.
_CUB_CLI = re.compile(
    r"(?:^|[;&|(]\s*)cub\s+(job|run|do|start|iterate|resume|program|portfolio|intake|worker)\b", re.M)

#: The flower's MCP verbs. `flower_status` is NOT here: reading the status is not running a flower.
_FLOWER_TOOLS = {"start_run", "flower_tick"}

#: How many non-scout subagent dispatches read as "opened petals concurrently".
_CONCURRENT_DISPATCHES = 2


def _content_blocks(msg: dict) -> Iterable[Any]:
    body = msg.get("message") or msg
    content = body.get("content")
    if isinstance(content, list):
        yield from content
    elif isinstance(content, str):
        yield {"type": "text", "text": content}


def _sha(text: str) -> str:
    """Must match what the hook stored. deploy/route-hook.py strips the prompt before hashing it."""
    return hashlib.sha256((text or "").strip().encode("utf-8", "replace")).hexdigest()


def _mcp_leaf(name: str) -> str:
    """`mcp__ambient__flower_tick` -> `flower_tick`. Server-agnostic on purpose: the flower tools are
    reachable through more than one server name and pinning one would silently stop measuring."""
    return name.split("__")[-1] if name.startswith("mcp__") else name


class _Transcript:
    """One session's transcript, reduced to the few facts compliance depends on.

    Everything is kept as (line_no, token) so a window can be applied afterwards. Line order is the only
    clock available in a JSONL transcript, and it is enough: it strictly separates before from after.
    """

    def __init__(self, lines: list[str]) -> None:
        self.prompts: list[tuple[int, str]] = []        # (line, sha) of each user prompt
        self.cub: list[int] = []                        # lines where the cub path was taken
        self.flower: list[int] = []                     # lines where the flower was run
        self.dispatch: list[int] = []                   # non-scout subagent dispatches
        self.scout: list[int] = []                      # tool-scout dispatches
        for n, raw in enumerate(lines):
            try:
                msg = json.loads(raw)
            except ValueError:
                continue                                # a truncated/corrupt line must not end the mine
            if not isinstance(msg, dict):
                continue
            is_user = msg.get("type") == "user"
            for b in _content_blocks(msg):
                if not isinstance(b, dict):
                    continue
                t = b.get("type")
                if t == "text":
                    self._text(n, b.get("text") or "", is_user)
                elif t == "tool_use":
                    self._tool(n, b.get("name"), b.get("input") or {})

    def _text(self, n: int, text: str, is_user: bool) -> None:
        if is_user:
            self.prompts.append((n, _sha(text)))
        for name in _COMMAND.findall(text):
            low = name.lower().lstrip("/")
            leaf = low.split(":")[-1]
            if low.startswith("cub") or leaf.startswith("cub"):
                self.cub.append(n)
            elif low.startswith("flower") or leaf.startswith("flower"):
                self.flower.append(n)

    def _tool(self, n: int, name: Any, inp: dict) -> None:
        if not isinstance(name, str):
            return
        if name in _DISPATCH_TOOLS:
            sub = str(inp.get("subagent_type") or "")
            if sub == _SCOUT_AGENT:
                self.scout.append(n)
                return
            if sub:
                self.dispatch.append(n)
            if sub.lower().startswith("cub") or sub.lower().split(":")[-1].startswith("cub"):
                self.cub.append(n)
            return
        if name == "Skill":
            skill = str(inp.get("skill") or "").lower()
            parts = [skill] + skill.split(":")
            if any(p.startswith("cub") for p in parts):
                self.cub.append(n)
            elif any(p.startswith("flower") for p in parts):
                self.flower.append(n)
            return
        if name == "Bash" and _CUB_CLI.search(str(inp.get("command") or "")):
            self.cub.append(n)
            return
        if _mcp_leaf(name) in _FLOWER_TOOLS:
            self.flower.append(n)

    # -- windows ---------------------------------------------------------------------------------
    def window_end(self, line: int, sha_set: set[str] | None) -> int:
        """Where the directive's window closes.

        For a build directive (`sha_set` = the shas of later cub/flower prompts) the window runs until
        the NEXT build ask supersedes it — acks and follow-up questions in between do not close it,
        because a cub build legitimately spans several turns. For the scout directive (`sha_set=None`)
        the window closes at the next routed prompt of any kind: "FIRST, before any build" is a
        this-turn instruction, and letting it run to the end of the session would credit an unrelated
        later dispatch.
        """
        for n, sha in self.prompts:
            if n <= line:
                continue
            if sha_set is None or sha in sha_set:
                return n
        return 1 << 30

    @staticmethod
    def _hit(lines: list[int], start: int, end: int, need: int = 1) -> bool:
        return sum(1 for n in lines if start < n < end) >= need


def _rows_for(conn: sqlite3.Connection, session_id: str) -> dict[str, list[dict[str, Any]]]:
    rd.ensure(conn)
    out: dict[str, list[dict[str, Any]]] = {}
    for r in conn.execute(
            "SELECT id, prompt_sha, route, blocks, complied, scout_dispatched FROM route_decisions "
            "WHERE session_id = ?", (session_id,)):
        out.setdefault(r["prompt_sha"], []).append(dict(r))
    return out


def _emitted(row: dict[str, Any]) -> set[str]:
    try:
        return set(json.loads(row.get("blocks") or "[]"))
    except (TypeError, ValueError):
        return set()


def mine_session(conn: sqlite3.Connection, path: Path) -> dict[str, int]:
    """Judge every route decision recorded for one transcript. Returns counts of CHANGED verdicts."""
    session_id = path.stem
    rows = _rows_for(conn, session_id)
    if not rows:
        return {"complied": 0, "scout": 0, "not_applicable": 0}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"complied": 0, "scout": 0, "not_applicable": 0}

    t = _Transcript(lines)
    build_shas = {sha for sha, rs in rows.items()
                  if any(r["route"] in MEASURABLE_ROUTES for r in rs)}

    verdicts: dict[int, bool] = {}
    scout_verdicts: dict[int, bool] = {}
    n_na = 0
    for line, sha in t.prompts:
        for row in rows.get(sha, []):
            route = row["route"]
            if route in MEASURABLE_ROUTES:
                end = t.window_end(line, build_shas)
                if route == "cub":
                    ok = t._hit(t.cub, line, end)
                else:
                    ok = (t._hit(t.flower, line, end)
                          or t._hit(t.dispatch, line, end, _CONCURRENT_DISPATCHES))
                # OR across occurrences: the same prompt text can appear more than once in a
                # transcript (resume / re-send), and one satisfied window is compliance.
                verdicts[row["id"]] = verdicts.get(row["id"], False) or ok
            else:
                n_na += 1
            if "scout" in _emitted(row):
                end = t.window_end(line, None)
                ok = t._hit(t.scout, line, end)
                scout_verdicts[row["id"]] = scout_verdicts.get(row["id"], False) or ok

    changed = scout_changed = 0
    current = {r["id"]: r for rs in rows.values() for r in rs}
    for rid, ok in verdicts.items():
        if current[rid]["complied"] is None or bool(current[rid]["complied"]) != ok:
            rd.mark_complied(conn, rid, ok)
            changed += 1
    for rid, ok in scout_verdicts.items():
        if current[rid]["scout_dispatched"] is None or bool(current[rid]["scout_dispatched"]) != ok:
            rd.mark_scout_dispatched(conn, rid, ok)
            scout_changed += 1
    return {"complied": changed, "scout": scout_changed, "not_applicable": n_na}


def _sessions(limit: int) -> list[Path]:
    if not PROJECTS.exists():
        return []
    return sorted(PROJECTS.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]


def mine(conn: sqlite3.Connection, limit: int = 60) -> dict[str, int]:
    """Mine the most recent `limit` transcripts. Idempotent — every write is an UPDATE on an existing
    row, and only changed verdicts are counted, so a second run reports zeros and the totals hold."""
    rd.ensure(conn)
    have = {r[0] for r in conn.execute(
        "SELECT DISTINCT session_id FROM route_decisions WHERE session_id IS NOT NULL")}
    total = {"sessions": 0, "complied": 0, "scout": 0, "not_applicable": 0, "no_transcript": 0}
    seen: set[str] = set()
    for path in _sessions(limit):
        if path.stem not in have:
            continue          # a transcript with no routing decisions — nothing to judge
        seen.add(path.stem)
        got = mine_session(conn, path)
        total["sessions"] += 1
        for k in ("complied", "scout", "not_applicable"):
            total[k] += got[k]
    # Rows whose session has no transcript on disk (test fixtures, an audit script, a deleted project)
    # can NEVER be measured. Saying so is the difference between "unmeasured" and "not measurable" —
    # and it is most of the table: the live scoreboard is dominated by rows written by the test suite and
    # by audit scripts against the REAL database, under session ids like `s1`, `s2`, `audit1`.
    missing = have - seen
    total["no_transcript"] = len(missing)
    total["no_transcript_rows"] = conn.execute(
        "SELECT COUNT(*) FROM route_decisions WHERE session_id IS NULL OR session_id NOT IN "
        "(SELECT value FROM json_each(?))", (json.dumps(sorted(seen)),)).fetchone()[0]
    return total
