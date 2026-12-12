"""Structured Claude Code signal — parse the transcripts Claude Code writes under
~/.claude/projects/*/*.jsonl into per-session build data (prompts, commands, edits,
project, branch). This is the clean, structured substitute for terminal OCR.

All local + read-only of your own transcripts; stored in the encrypted DB.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

PROJECTS = Path.home() / ".claude" / "projects"
_EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def _project_name(cwd: str | None) -> str | None:
    """Name a project by its git-repo root (so subdirs collapse to the repo and
    home-dir sessions don't all show up as the username). Falls back to the cwd
    basename, or 'home' for the bare home directory."""
    if not cwd:
        return None
    p = Path(cwd)
    for d in (p, *p.parents):
        try:
            if (d / ".git").exists():
                return d.name
        except OSError:
            break
    if p == Path.home():
        return "home"
    return p.name


def _git_root_name(path: str) -> str | None:
    p = Path(path)
    for d in (p, *p.parents):
        try:
            if (d / ".git").exists():
                return d.name
        except OSError:
            break
    return None


def _derive_project(cwd: str | None, edit_paths: list[str]) -> str | None:
    """Attribute the session to the repo where edits actually LANDED (works even
    when Claude was launched from home and edited a repo via absolute paths).
    Falls back to the cwd-based name."""
    roots: dict[str, int] = {}
    seen: dict[str, str | None] = {}
    for fp in edit_paths:
        parent = str(Path(fp).parent)
        if parent not in seen:
            seen[parent] = _git_root_name(parent)
        root = seen[parent]
        if root:
            roots[root] = roots.get(root, 0) + 1
    if roots:
        return max(roots, key=roots.get)
    return _project_name(cwd)


def _user_text(content) -> str | None:
    """Real prompt text from a user message, or None if it's a tool result."""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_result":
                return None
            if b.get("type") == "text":
                parts.append(b.get("text", ""))
        return " ".join(parts).strip()
    return None


# Harness/skill scaffolding injected as "user" messages — not your real prompts.
_SCAFFOLD = ("<", "caveat:", "base directory", "[request interrupted", "api error",
             "# cub", "run the **", "this session is being continued",
             "please continue", "your task is to create")
# Redirect markers that signal the previous prompt didn't land.
_REDIRECT = ("no", "nope", "actually", "wait", "undo", "revert", "instead", "stop",
             "that's not", "thats not", "that's wrong", "you didn't", "you broke",
             "still ", "that didn't")


def _is_real_prompt(text: str | None) -> bool:
    if not text or len(text) <= 3:
        return False
    t = text.lstrip().lower()
    return not any(t.startswith(s) for s in _SCAFFOLD)


def _is_correction(text: str) -> bool:
    """Does this prompt look like a correction/retry of the previous one?"""
    t = text.strip().lower()
    return len(t) < 12 or any(t.startswith(m) for m in _REDIRECT)


def _parse(path: Path) -> dict | None:
    prompts: list[dict] = []
    commands = edits = 0
    agents = parallel_turns = max_parallel = plan_gates = 0  # orchestration topology
    cwd = branch = start = end = None
    edit_paths: list[str] = []
    cur: dict | None = None   # the prompt-turn currently accumulating outcomes
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    m = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = m.get("timestamp")
                if ts:
                    start = start or ts
                    end = ts
                cwd = cwd or m.get("cwd")
                # Prefer the first REAL branch name over the "HEAD" placeholder Claude Code writes
                # into subagent transcripts (engine/code._resolve_branch handles the all-placeholder
                # case by asking the working tree).
                gb = m.get("gitBranch")
                if gb and (not branch or str(branch).strip().lower() == "head"):
                    branch = gb
                msg = m.get("message")
                if not isinstance(msg, dict):
                    continue
                if m.get("type") == "user" and msg.get("role") == "user":
                    content = msg.get("content")
                    if isinstance(content, list) and cur is not None:
                        for b in content:
                            if isinstance(b, dict) and b.get("type") == "tool_result" \
                                    and b.get("is_error"):
                                cur["errors_after"] += 1
                    txt = _user_text(content)
                    if _is_real_prompt(txt):
                        if cur is not None and _is_correction(txt):
                            cur["corrected"] = 1
                        cur = {"ts": ts, "text": txt[:2000], "edits_after": 0,
                               "commands_after": 0, "errors_after": 0, "corrected": 0}
                        prompts.append(cur)
                elif m.get("type") == "assistant" and isinstance(msg.get("content"), list):
                    tool_uses = [b for b in msg["content"]
                                 if isinstance(b, dict) and b.get("type") == "tool_use"]
                    # Topology: a turn issuing >1 tool_use = concurrent fan; track peak width.
                    if len(tool_uses) > 1:
                        parallel_turns += 1
                    max_parallel = max(max_parallel, len(tool_uses))
                    for b in tool_uses:
                        name = b.get("name")
                        if name == "Bash":
                            commands += 1
                            if cur:
                                cur["commands_after"] += 1
                        elif name in _EDIT_TOOLS:
                            edits += 1
                            if cur:
                                cur["edits_after"] += 1
                            inp = b.get("input") or {}
                            fp = inp.get("file_path") or inp.get("notebook_path")
                            if fp:
                                edit_paths.append(fp)
                        elif name == "Agent":        # subagent spawn = fan-out width
                            agents += 1
                        elif name == "ExitPlanMode":  # deliberate plan-then-act gate
                            plan_gates += 1
    except OSError:
        return None
    return {"prompts": prompts, "commands": commands, "edits": edits,
            "agents": agents, "parallel_turns": parallel_turns,
            "max_parallel": max_parallel, "plan_gates": plan_gates,
            "cwd": cwd, "branch": branch, "start": start, "end": end,
            "project": _derive_project(cwd, edit_paths)}


def _upsert(conn: sqlite3.Connection, sid: str, mtime: float, rec: dict) -> None:
    project = rec["project"]
    conn.execute(
        "INSERT INTO code_sessions (session_id, project, cwd, git_branch, "
        "started_at, ended_at, prompts, commands, edits, "
        "agents, parallel_turns, max_parallel, plan_gates, source_mtime) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET "
        "project=excluded.project, cwd=excluded.cwd, git_branch=excluded.git_branch, "
        "started_at=excluded.started_at, ended_at=excluded.ended_at, "
        "prompts=excluded.prompts, commands=excluded.commands, edits=excluded.edits, "
        "agents=excluded.agents, parallel_turns=excluded.parallel_turns, "
        "max_parallel=excluded.max_parallel, plan_gates=excluded.plan_gates, "
        "source_mtime=excluded.source_mtime, "
        "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')",
        (sid, project, rec["cwd"], rec["branch"], rec["start"], rec["end"],
         len(rec["prompts"]), rec["commands"], rec["edits"],
         rec["agents"], rec["parallel_turns"], rec["max_parallel"], rec["plan_gates"], mtime))
    conn.execute("DELETE FROM code_prompts WHERE session_id = ?", (sid,))
    conn.executemany(
        "INSERT INTO code_prompts (session_id, project, ts, text, edits_after, "
        "commands_after, errors_after, corrected) VALUES (?,?,?,?,?,?,?,?)",
        [(sid, project, p["ts"], p["text"], p["edits_after"], p["commands_after"],
          p["errors_after"], p["corrected"]) for p in rec["prompts"]])


def ingest(conn: sqlite3.Connection, max_files: int = 40) -> int:
    """Parse recent/changed transcript files into code_sessions + code_prompts.
    Incremental: skips sessions whose file is unchanged; capped per call so a
    492MB backlog catches up over several polls. Returns sessions processed."""
    if not PROJECTS.exists():
        return 0
    existing = {r["session_id"]: (r["source_mtime"] or 0.0)
                for r in conn.execute("SELECT session_id, source_mtime FROM code_sessions")}
    files = sorted(PROJECTS.glob("**/*.jsonl"),  # recursive: nested worktrees too
                   key=lambda p: p.stat().st_mtime, reverse=True)
    done = 0
    for f in files:
        try:
            mtime = f.stat().st_mtime
        except OSError:
            continue
        sid = f.stem
        if sid in existing and mtime <= existing[sid] + 0.5:
            continue  # unchanged since last parse
        rec = _parse(f)
        if rec is None:
            continue
        _upsert(conn, sid, mtime, rec)
        done += 1
        if done >= max_files:
            break
    return done
