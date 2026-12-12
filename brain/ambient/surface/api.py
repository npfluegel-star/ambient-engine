"""Localhost surfacing API (127.0.0.1:8765) for the Swift menubar.

Read-mostly: list new catches, fetch a bundle, and mark a catch's status when
the user acts on it. Bound to loopback only — never exposed off-device.
"""

from __future__ import annotations

import json

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ambient.store import catches, db, entities, events

app = FastAPI(title="Ambient Surface", docs_url=None, redoc_url=None)


class ActRequest(BaseModel):
    catch_id: str
    action: str  # surfaced | acted | dismissed


class GradeRequest(BaseModel):
    catch_id: str
    verdict: str           # up | down
    note: str | None = None  # optional "why" on a 👎


class CoachRequest(BaseModel):
    prompt: str


class BriefRequest(BaseModel):
    cwd: str | None = None
    project: str | None = None


class CornerRequest(BaseModel):
    transcript_path: str
    session_id: str | None = None


class CornerLiveRequest(BaseModel):
    transcript_path: str
    event: str                       # PreToolUse | PostToolUse
    tool_name: str
    tool_input: dict | None = None
    session_id: str


def _summary(conn, row) -> dict:
    return {
        "catch_id": row["catch_id"],
        "trigger": row["trigger"],
        "headline": row["headline"],
        "entity": entities.canonical_for(conn, row["entity_id"]) if row["entity_id"] else None,
        "rationale": row["rationale"],
        "suggested_prompt": row["suggested_prompt"],
        "summary": row["summary"],
        "created_at": row["created_at"],
        "status": row["status"],
        "relevance": row["relevance"],
    }


@app.get("/health")
def health() -> dict:
    conn = db.connect()
    try:
        return {
            "ok": True,
            "events": events.count(conn),
            "catches_new": len(catches.list_by_status(conn, "new")),
        }
    finally:
        conn.close()


@app.get("/status")
def status() -> dict:
    from ambient import status as status_mod

    conn = db.connect()
    try:
        return status_mod.collect(conn)
    finally:
        conn.close()


@app.get("/hermes-health")
def hermes_health() -> dict:
    """Dispatch health for the menubar: is the circuit breaker tripped, and why.
    {'tripped': False} when healthy; otherwise carries the trip time + reason."""
    from ambient.hermes import dispatcher

    return dispatcher.breaker_status()


@app.get("/catches")
def list_catches(status: str = "new", limit: int = 20) -> dict:
    conn = db.connect()
    try:
        return {"catches": [_summary(conn, r)
                            for r in catches.list_by_status(conn, status, limit)]}
    finally:
        conn.close()


@app.get("/catch/{catch_id}")
def get_catch(catch_id: str) -> dict:
    conn = db.connect()
    try:
        from ambient.store import queries as q

        row = q.catch_by_id(conn, catch_id)
        if row is None:
            raise HTTPException(404, "no such catch")
        return json.loads(row["payload"])
    finally:
        conn.close()


@app.post("/wipe")
def wipe() -> dict:
    from ambient.engine import wipe as wipe_engine

    conn = db.connect()
    try:
        return wipe_engine.wipe_data(conn)
    finally:
        conn.close()


@app.post("/act")
def act(req: ActRequest) -> dict:
    if req.action not in {"surfaced", "acted", "dismissed"}:
        raise HTTPException(400, "bad action")
    conn = db.connect()
    try:
        ok = catches.set_status(conn, req.catch_id, req.action)
        if not ok:
            raise HTTPException(404, "no such catch")
        return {"ok": True, "catch_id": req.catch_id, "status": req.action}
    finally:
        conn.close()


@app.post("/grade")
def grade(req: GradeRequest) -> dict:
    """👍/👎 a catch (with an optional 'why' note on 👎) — feeds the flywheel."""
    status = "acted" if req.verdict.strip().lower() in {"up", "good", "👍"} else "dismissed"
    conn = db.connect()
    try:
        ok = catches.grade(conn, req.catch_id, status, req.note)
        if not ok:
            raise HTTPException(404, "no such catch")
        return {"ok": True, "catch_id": req.catch_id, "status": status,
                "note": req.note}
    finally:
        conn.close()


@app.post("/coach")
def coach(req: CoachRequest) -> dict:
    """Instant rule-based prompt coaching for the Claude Code UserPromptSubmit hook.
    Returns {weak, message}; the hook injects `message` as context on weak prompts."""
    from ambient.engine import prompts

    conn = db.connect()
    try:
        return prompts.coach(conn, req.prompt or "")
    finally:
        conn.close()


@app.post("/corner/debrief")
def corner_debrief(req: CornerRequest) -> dict:
    """Session-end debrief for the Claude Code Stop hook. Given the finished transcript
    path, run the Corner's detectors + reach-engine and return {markdown} (one reach) or
    markdown=None. Reads the transcript only; writes just the local reach-state."""
    from ambient.corner.debrief import debrief_path

    try:
        md = debrief_path(req.transcript_path)
    except Exception:
        md = None  # fail-open: never let a coaching miss disturb a session
    return {"markdown": md}


@app.post("/corner/live")
def corner_live(req: CornerLiveRequest) -> dict:
    """Mid-build live nudge for the Claude Code PreToolUse/PostToolUse hook. Returns
    {markdown} (one terse reach) or markdown=None. Reads the in-progress transcript,
    writes only the local reach-state. Fail-open."""
    from ambient.corner.live import live_check

    try:
        md = live_check(req.transcript_path, req.event, req.tool_name,
                        req.tool_input, req.session_id)
    except Exception:
        md = None
    return {"markdown": md}


@app.post("/brief")
def brief(req: BriefRequest) -> dict:
    """Project session-start brief for the Claude Code SessionStart hook. Resolves
    the project from cwd (git root) and returns {project, markdown} or markdown=None."""
    from ambient.engine import code
    from ambient.enrich.claude_code import _project_name

    conn = db.connect()
    try:
        project = req.project or _project_name(req.cwd or "")
        if not project:
            return {"project": None, "markdown": None}
        return code.brief(conn, project) or {"project": project, "markdown": None}
    finally:
        conn.close()
