"""Build & prompt intelligence over the Claude Code signal (code_sessions /
code_prompts). Read-only query helpers behind the MCP tools.
"""

from __future__ import annotations

import re
import sqlite3
import subprocess
from pathlib import Path

from ambient.store import queries as q


def _fts_query(text: str) -> str | None:
    """Turn a free-text query into an FTS5 MATCH expression (any term), or None."""
    toks = re.findall(r"[A-Za-z0-9_]{2,}", text or "")
    return " OR ".join(f'"{t}"' for t in toks[:12]) if toks else None


# Claude Code writes `"gitBranch": "HEAD"` into SUBAGENT transcripts — a harness artifact, not a
# branch anyone was ever on. Ingest stores it faithfully, so the brief used to report
# "branch `HEAD`", which is both wrong and uninformative. These are the values that mean
# "no real branch name recorded" and must be re-resolved from the working tree instead.
_PLACEHOLDER_BRANCHES = {"head", "detached", "(detached)", "none", "null", "unknown", "-"}


def _git(cwd: str, *args: str) -> str | None:
    """One short read-only git command in `cwd`; None on any failure (missing git, not a repo, timeout)."""
    try:
        r = subprocess.run(("git", "-C", cwd, *args), capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return r.stdout.strip() or None


def _resolve_branch(stored: str | None, cwd: str | None) -> str | None:
    """The branch to REPORT for a session.

    A real recorded branch name wins (that is genuinely where the session was). A PLACEHOLDER
    (`HEAD`) carries no information, so fall back to the working tree: `symbolic-ref --short HEAD`
    gives the attached branch, and a GENUINELY detached HEAD is reported honestly as
    `detached at <short-sha>` — never the bare, meaningless "HEAD"."""
    s = (stored or "").strip()
    if s and s.lower() not in _PLACEHOLDER_BRANCHES:
        return s
    if not cwd:
        return None
    try:
        if not Path(cwd).is_dir():
            return None
    except OSError:
        return None
    live = _git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD")
    if live:
        return live
    sha = _git(cwd, "rev-parse", "--short", "HEAD")
    if sha:
        return f"detached at {sha}"
    return None


def projects(conn: sqlite3.Connection, limit: int = 12) -> list[dict]:
    """What you're building: per-project rollup, most-recently-active first."""
    rows = conn.execute(
        "SELECT project, COUNT(*) sessions, SUM(prompts) prompts, "
        "SUM(commands) commands, SUM(edits) edits, MAX(ended_at) last_active, "
        "MIN(started_at) first_seen FROM code_sessions WHERE project IS NOT NULL "
        "GROUP BY project ORDER BY last_active DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def resume(conn: sqlite3.Connection, project: str) -> dict | None:
    """Where you left off in a project's most recent Claude Code session."""
    s = conn.execute(
        "SELECT session_id, git_branch, cwd, started_at, ended_at, prompts, commands, "
        "edits FROM code_sessions WHERE project = ? ORDER BY ended_at DESC LIMIT 1",
        (project,)).fetchone()
    if s is None:
        return None
    recent = conn.execute(
        "SELECT text FROM code_prompts WHERE session_id = ? ORDER BY ts DESC LIMIT 5",
        (s["session_id"],)).fetchall()
    return {
        "project": project, "branch": _resolve_branch(s["git_branch"], s["cwd"]),
        "last_active": s["ended_at"],
        "prompts": s["prompts"], "commands": s["commands"], "edits": s["edits"],
        "recent_prompts": [r["text"] for r in reversed(recent)],
    }


def search_prompts(conn: sqlite3.Connection, query: str, limit: int = 20) -> list[dict]:
    """Search across your accumulated Claude Code prompts — FTS bm25-ranked, with a
    LIKE fallback when there are no usable tokens or FTS5 is unavailable."""
    m = _fts_query(query)
    if m:
        try:
            return [dict(r) for r in conn.execute(
                "SELECT cp.project, cp.ts, cp.text FROM code_prompts_fts f "
                "JOIN code_prompts cp ON cp.id = f.rowid "
                "WHERE code_prompts_fts MATCH ? ORDER BY bm25(code_prompts_fts) "
                "LIMIT ?", (m, limit)).fetchall()]
        except sqlite3.OperationalError:
            pass
    return [dict(r) for r in conn.execute(
        "SELECT project, ts, text FROM code_prompts WHERE text LIKE ? "
        "ORDER BY ts DESC LIMIT ?", (f"%{query}%", limit)).fetchall()]


def stuck_sessions(conn: sqlite3.Connection, since_iso: str,
                   min_commands: int = 20, max_edits: int = 3) -> list[dict]:
    """Recent sessions that look like a debugging spiral: lots of commands run,
    little code actually landing."""
    rows = conn.execute(
        "SELECT session_id, project, started_at, ended_at, prompts, commands, edits "
        "FROM code_sessions WHERE ended_at >= ? AND commands >= ? AND edits <= ? "
        "ORDER BY ended_at DESC", (since_iso, min_commands, max_edits)).fetchall()
    return [dict(r) for r in rows]


def returned_projects(conn: sqlite3.Connection, recent_iso: str,
                      gap_days: int = 5) -> list[dict]:
    """Projects you just picked back up after a gap — newest session is recent and
    the one before it was >= gap_days earlier. Returns resume context."""
    from datetime import datetime

    out = []
    projects = [r["project"] for r in conn.execute(
        "SELECT DISTINCT project FROM code_sessions WHERE project IS NOT NULL "
        "AND ended_at >= ?", (recent_iso,)).fetchall()]
    for proj in projects:
        last2 = conn.execute(
            "SELECT session_id, started_at, ended_at FROM code_sessions "
            "WHERE project = ? ORDER BY ended_at DESC LIMIT 2", (proj,)).fetchall()
        if len(last2) < 2:
            continue
        new, prev = last2[0], last2[1]
        try:
            gap = (datetime.fromisoformat(new["started_at"].replace("Z", "+00:00"))
                   - datetime.fromisoformat(prev["ended_at"].replace("Z", "+00:00")))
        except (ValueError, AttributeError):
            continue
        if gap.days < gap_days:
            continue
        # "Where you left off" = the prior session's last prompts.
        recent = conn.execute(
            "SELECT text FROM code_prompts WHERE session_id = ? ORDER BY ts DESC "
            "LIMIT 5", (prev["session_id"],)).fetchall()
        out.append({"project": proj, "away_days": gap.days,
                    "session_id": new["session_id"], "last_active": prev["ended_at"],
                    "recent_prompts": [r["text"] for r in reversed(recent)]})
    return out


def ship_log(conn: sqlite3.Connection, since_iso: str) -> list[dict]:
    """What you built over a window, per project (most code landed first)."""
    rows = conn.execute(
        "SELECT project, COUNT(*) sessions, SUM(prompts) prompts, "
        "SUM(commands) commands, SUM(edits) edits FROM code_sessions "
        "WHERE ended_at >= ? AND project IS NOT NULL GROUP BY project "
        "ORDER BY edits DESC", (since_iso,)).fetchall()
    return [dict(r) for r in rows]


def find_prior_work(conn: sqlite3.Connection, query: str,
                    exclude_project: str | None = None, limit: int = 8) -> list[dict]:
    """How you've tackled similar things in OTHER repos — effective prompts matching
    the query, biased to ones that landed edits. FTS bm25-ranked (relevance), with a
    LIKE fallback. Cross-project engineering memory."""
    m = _fts_query(query)
    if m:
        sql = ("SELECT cp.project, cp.text, cp.edits_after FROM code_prompts_fts f "
               "JOIN code_prompts cp ON cp.id = f.rowid "
               "WHERE code_prompts_fts MATCH ? AND cp.edits_after >= 1 "
               "AND cp.corrected = 0")
        args: list = [m]
        if exclude_project:
            sql += " AND (cp.project IS NULL OR cp.project != ?)"
            args.append(exclude_project)
        sql += " ORDER BY bm25(code_prompts_fts), cp.edits_after DESC LIMIT ?"
        args.append(limit)
        try:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]
        except sqlite3.OperationalError:
            pass
    sql = ("SELECT project, text, edits_after FROM code_prompts "
           "WHERE text LIKE ? AND edits_after >= 1 AND corrected = 0")
    args = [f"%{query}%"]
    if exclude_project:
        sql += " AND (project IS NULL OR project != ?)"
        args.append(exclude_project)
    sql += " ORDER BY edits_after DESC LIMIT ?"
    args.append(limit)
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def project_health(conn: sqlite3.Connection, stale_days: int = 7,
                   limit: int = 20) -> list[dict]:
    """Per-project status for the cockpit: active / idle / stalled / stuck."""
    now = q.utc_now()
    stuck = {s["project"] for s in stuck_sessions(conn, q.ago(3 * 24 * 60))}
    out = []
    for p in projects(conn, limit=limit):
        days = None
        try:
            from datetime import datetime
            days = (now - datetime.fromisoformat(
                (p["last_active"] or "").replace("Z", "+00:00"))).days
        except (ValueError, AttributeError):
            pass
        if p["project"] in stuck:
            status = "stuck"
        elif days is not None and days >= stale_days:
            status = "stalled"
        elif days is not None and days <= 2:
            status = "active"
        else:
            status = "idle"
        out.append({**p, "days_since": days, "status": status})
    return out


def _queue_summary(conn: sqlite3.Connection) -> str:
    """One line on what's waiting in the Ambient queue, so the inbox is SEEN every time
    the user opens Claude Code (not remembered). Empty string when nothing's waiting."""
    from ambient.store import decisions

    n_catch = conn.execute("SELECT COUNT(*) FROM catches WHERE status='new'").fetchone()[0]
    n_dec = len(decisions.due_for_review(conn))
    n_owed = 0
    try:
        from ambient.config import Settings
        if Settings.load().comms_radar:
            from ambient.engine import owed
            n_owed = len(owed.owed_states(conn))
    except Exception:  # noqa: BLE001 — the nudge must never break the brief
        pass
    parts = []
    if n_catch:
        parts.append(f"{n_catch} catch{'es' if n_catch != 1 else ''}")
    if n_dec:
        parts.append(f"{n_dec} decision{'s' if n_dec != 1 else ''} due for review")
    if n_owed:
        parts.append(f"{n_owed} owed repl{'ies' if n_owed != 1 else 'y'}")
    if not parts:
        return ""
    return ("📥 Ambient queue: " + " · ".join(parts)
            + " — run `/ambient` to drain it (and feed the twin).")


def brief(conn: sqlite3.Connection, project: str) -> dict | None:
    """A concise session-start brief: the Ambient queue (catches/decisions/owed waiting) +,
    if this is a known repo, where you left off + a coaching reminder. None if nothing."""
    from ambient.engine import prompts as prompts_engine

    lines: list[str] = []
    r = resume(conn, project)
    if r is not None:
        vel = conn.execute(
            "SELECT COUNT(*) AS sessions, COALESCE(SUM(edits),0) AS edits "
            "FROM code_sessions WHERE project = ? AND ended_at >= ?",
            (project, q.ago(14 * 24 * 60))).fetchone()
        lines.append(f"**{project}** — last active {(r['last_active'] or '')[:10]}"
                     + (f", branch `{r['branch']}`" if r.get("branch") else "") + ".")
        if r.get("recent_prompts"):
            lines.append("Where you left off: " + " · ".join(
                f'"{p[:90]}"' for p in r["recent_prompts"][-2:]))
        if vel["sessions"]:
            lines.append(f"Last 2 weeks: {vel['sessions']} session(s), {vel['edits']} edits.")
        ww = prompts_engine.what_works(conn)
        if ww.get("patterns"):
            top = ww["patterns"][0]
            lines.append(f"Reminder — your prompts land best when **{top['pattern']}** "
                         f"(+{int(top['lift'] * 100)}%); call find_prior_work to recall how "
                         f"you solved similar things in other repos.")
    queue = _queue_summary(conn)
    if queue:
        lines.append(queue)
    std = _standard_queue(conn)
    if std:
        lines.append(std)
    for line in (_flower_merge_line(conn), _flower_pending_line(conn),
                 _hook_surface_line(conn)):
        if line:
            lines.append(line)
    if not lines:
        return None
    return {"project": project, "markdown": "[Ambient brief] " + "  \n".join(lines)}


def _flower_merge_line(conn: sqlite3.Connection) -> str:
    """ONE line when a flower item is one merge away, or stuck behind a seal nobody has been told about.

    Deliberately SILENT when there is nothing — a line that always prints is wallpaper, and this stack already
    has a hook that fired 619 times about a command that did not exist. Fail-open: any error → silence.
    Not repo-scoped, because a work-item carries no repo; the count is global and says so.
    """
    try:
        from ambient.engine import loop as loop_engine
        b = loop_engine.merge_ready(conn)
        ready, sealless = b["merge_ready"], b["blocked_on_seal"]
    except Exception:  # noqa: BLE001
        return ""
    if not ready and not sealless:
        return ""
    bits = []
    if ready:
        bits.append(f"**{len(ready)} flower item(s) MERGE-READY** (`bin/flower-merge`)")
    if sealless:
        bits.append(f"{len(sealless)} blocked on an unsealed oracle (`ambient seal-oracle`)")
    return "🌸 " + " · ".join(bits) + " — run `ambient flower-ready` for the exact commands."


def _hook_surface_line(conn: sqlite3.Connection) -> str:
    """ONE line when the HOOK SURFACE changed since last session. Silent when unchanged, and silent on a
    first run (which just establishes the baseline).

    Why a change-line and not a report: `ecc@ecc` installed itself and registered 21 `node -e` hooks —
    four firing on every Bash call — and that went unnoticed for days because nothing watches. A full
    report every session would be wallpaper; a diff is actionable exactly once, when it happens.
    """
    try:
        from ambient.engine import hook_surface as hs
        d = hs.diff_since_last(conn)
    except Exception:  # noqa: BLE001 — a brief must never fail over a diagnostic
        return ""
    if not d:
        return ""
    parts = []
    for src, n in d["added"][:2]:
        parts.append(f"+{n} from `{src}`")
    for src, n in d["removed"][:2]:
        parts.append(f"-{n} from `{src}`")
    detail = ", ".join(parts) or f"{d['before']} -> {d['after']}"
    return (f"🪝 Hook surface changed: {d['before']} -> {d['after']} ({detail}). "
            f"`ambient hook-surface --measure` to see what it costs per prompt and per tool call.")


def _flower_pending_line(conn: sqlite3.Connection) -> str:
    """ONE line when flower work-items are stranded `pending` — the 49-item pile that has advanced since
    2026-07-23 because every session that could advance them ended. Silent at zero. Fail-open."""
    try:
        from ambient.store import run as run_store
        runs = run_store.runs_by_status(conn, "pending")
    except Exception:  # noqa: BLE001
        return ""
    if not runs:
        return ""
    total = sum(r["count"] for r in runs)
    newest = runs[0]
    stale = ""
    try:
        from datetime import datetime, timezone
        when = datetime.fromisoformat((newest["newest"] or "").replace("Z", "+00:00"))
        days = (datetime.now(timezone.utc) - when).days
        stale = f", idle {days}d" if days >= 1 else ", touched today"
    except ValueError:
        pass
    return (f"🌱 {total} flower work-item(s) still pending across {len(runs)} run(s) — newest "
            f"`{newest['run_id']}`{stale}. `ambient flower-triage` to close out the abandoned ones "
            "(dry run by default).")


def _standard_queue(conn: sqlite3.Connection) -> str | None:
    """What the self-improving Standard layer has queued for the user (self-fired by the autopilot) — surfaced so he
    ratifies/reviews without ever having to call a tool. Fail-open: any error → nothing."""
    try:
        from ambient.engine import autopilot
        s = autopilot.summarize(conn)
    except Exception:  # noqa: BLE001
        return None
    bits: list[str] = []
    n = s.get("rubric_proposals_pending") or 0
    if n:
        bits.append(f"**{n} rubric proposal(s)** await your ratify (GEPA found a sharper verifier — "
                    "call pending_rubric_proposals to review, ratify_rubric to land)")
    earned = s.get("auto_earned") or []
    if earned:
        bits.append(f"action-class(es) newly at AUTO by track record: {', '.join(earned[:5])}")
    return " · ".join(bits) if bits else None
