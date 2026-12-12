"""Decision-point extraction — turn transcripts into drive_episodes.

Two things live here:
  1. `decision_points(path)` — the SHARED walker (used by both the Claude command's guidance and the
     qwen path): buffer each assistant turn's text + tool_use names, and when the user's next real prompt
     arrives, emit a `(prior_action → user_action)` decision point. Reuses enrich/claude_code parsing.
  2. `extract(conn)` — the qwen UPKEEP engine: walk only new/changed transcripts, assign a deterministic
     action_class, optionally enrich (situation/principle) via qwen, and write source='qwen' episodes.

The Claude quality engine does NOT live here — it's the /drive-extract command calling the MCP
record_drive_episode tool. This module is model-free except the optional qwen enrichment (fail-open).
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from ambient.enrich import claude_code as cc
from ambient.store import episodes

# --- deterministic action_class (reused by both engines as the first pass) ------------------

_RE_REBUILD = re.compile(r"\b(rebuild|re-?architect|restructure|start over|from scratch|scrap "
                         r"(?:it|this|that)|redo (?:it|this|from)|redesign|steps? back|tear (?:it|this) down)\b", re.I)
_RE_COMMIT = re.compile(r"\b(commit|push|ship it|merge)\b", re.I)
_RE_REPRODUCE = re.compile(r"\b(reproduce|repro|write a (?:failing )?test|add a test|test first)\b", re.I)
_RE_REVIEW = re.compile(r"\b(review|evaluat|adversarial|red[- ]?team|critic|check (?:the|this|for) )\b", re.I)
_RE_FANOUT = re.compile(r"\b(fan out|parallel|subagents?|in parallel|multiple agents)\b", re.I)
_RE_VERIFY = re.compile(r"\b(verify|run the tests|make sure|confirm|does it pass)\b", re.I)
_RE_APPROVE = re.compile(r"^\s*(yes|yep|yeah|lgtm|approve|ship it|do it|go|perfect|great|nice)\b", re.I)
_RE_PIVOT = re.compile(r"\b(instead|pivot|different (?:approach|angle|way)|change tack|new plan)\b", re.I)
# a genuine redirect at the START of the prompt (word-boundary so "no" doesn't match "now"/"note")
_RE_CORRECTION = re.compile(r"^\s*(no|nope|actually|wait|don'?t|stop|revert|undo|instead|scratch that"
                            r"|that'?s not|not quite|hold on|that'?s wrong|you didn'?t|you broke)\b", re.I)


def classify(user_action: str, prior_tools: list[str] | None = None) -> str:
    """Deterministic next-drive class from the user's verbatim prompt (+ what the AI had just done)."""
    t = (user_action or "").strip()
    low = t.lower()
    # a short positive ("yes", "lgtm", "ship it") is an APPROVAL, not a correction — check it first
    if _RE_APPROVE.match(low) and len(t.split()) <= 6:
        return "approve"
    if _RE_CORRECTION.match(t):
        return "rebuild" if _RE_REBUILD.search(low) else "correct"
    if _RE_REBUILD.search(low):
        return "rebuild"
    if _RE_PIVOT.search(low):
        return "pivot"
    if _RE_COMMIT.search(low):
        return "commit"
    if _RE_REPRODUCE.search(low):
        return "reproduce"
    if _RE_FANOUT.search(low):
        return "fan_out"
    if _RE_REVIEW.search(low):
        return "review"
    if _RE_VERIFY.search(low):
        return "verify"
    if t.endswith("?") or low.startswith(("what", "why", "how", "should", "can you", "could you", "is ")):
        return "question"
    if len(t.split()) <= 4:
        return "continue"
    return "next_subtask"


# --- the shared decision-point walker ------------------------------------------------------

def _summarize_prior(asst: dict[str, Any] | None) -> str:
    if not asst:
        return "(session start — no prior AI action)"
    text = (asst.get("text") or "").strip()
    tools = asst.get("tools") or []
    tool_str = f" [tools: {', '.join(dict.fromkeys(tools))}]" if tools else ""
    return (text[:400] + tool_str).strip() or (tool_str.strip() or "(AI acted with no text)")


def decision_points(path: Path) -> list[dict[str, Any]]:
    """Walk one transcript into `(prior_action → user_next_prompt)` decision points. Model-free."""
    points: list[dict[str, Any]] = []
    last_assistant: dict[str, Any] | None = None
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    m = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = m.get("timestamp")
                msg = m.get("message")
                if not isinstance(msg, dict):
                    continue
                if m.get("type") == "assistant" and isinstance(msg.get("content"), list):
                    text_parts, tools = [], []
                    for b in msg["content"]:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "text":
                            text_parts.append(b.get("text", ""))
                        elif b.get("type") == "tool_use":
                            tools.append(b.get("name"))
                    last_assistant = {"text": " ".join(text_parts).strip(), "tools": tools, "ts": ts}
                elif m.get("type") == "user" and msg.get("role") == "user":
                    txt = cc._user_text(msg.get("content"))
                    # A "next drive" is a the user prompt that FOLLOWS a real AI turn. A session-opener (or a
                    # second consecutive the user prompt) has no fresh prior action → it is NOT a decision
                    # point and would collapse to an identical "no prior action" embedding. Skip it.
                    if cc._is_real_prompt(txt) and last_assistant is not None:
                        points.append({
                            "ts": ts,
                            "prior_action": _summarize_prior(last_assistant),
                            "prior_tools": last_assistant.get("tools") or [],
                            "user_action": txt[:2000],
                            # did the redline gate fire on the prior turn? detect on the FULL text
                            # (the ⚠ marker lands at the end, past the prior_action truncation)
                            "flagged": episodes.has_flag(last_assistant.get("text")),
                        })
                        last_assistant = None   # consume — one prompt per prior action
    except OSError:
        return []
    return points


# --- qwen enrichment (upkeep engine; fail-open) --------------------------------------------

_ENRICH_PROMPT = """You are labeling how a developer (the user) drove a coding session. Given what the AI had
just done and the user's EXACT next message, output STRICT JSON: {{"situation": "<one sentence: what was
happening>", "principle": "<one short inferred sentence: why he likely steered this way — an INFERENCE>"}}.
Ground the situation in the facts below; do not invent details. No prose outside the JSON.

WHAT THE AI JUST DID:
{prior}

THE USER'S EXACT NEXT MESSAGE:
{user_move}
"""


def _enrich_qwen(point: dict[str, Any]) -> dict[str, Any]:
    """Situation + principle via qwen. Fail-open: on any failure, situation=prior_action, principle=None."""
    from ambient.llm import ollama_client
    fallback = {"situation": point.get("prior_action"), "principle": None}
    if not ollama_client.available():
        return fallback
    prompt = _ENRICH_PROMPT.format(prior=ollama_client.fit(point.get("prior_action", ""), 1200),
                                   user_move=ollama_client.fit(point.get("user_action", ""), 800))
    out = ollama_client.reason(prompt, tier="small", num_predict=160)
    if not out:
        return fallback
    try:
        start, end = out.index("{"), out.rindex("}") + 1
        d = json.loads(out[start:end])
        return {"situation": (d.get("situation") or point.get("prior_action")),
                "principle": d.get("principle")}
    except (ValueError, json.JSONDecodeError):
        return fallback


def extract(conn: sqlite3.Connection, limit_files: int = 60, enrich: bool = True) -> dict[str, Any]:
    """qwen UPKEEP: walk new/changed transcripts → deterministic class → optional qwen enrich → write
    source='qwen' episodes (INSERT OR IGNORE, never clobbers a claude row). Incremental + fail-open."""
    if not cc.PROJECTS.exists():
        return {"written": 0, "reason": "no transcripts dir"}
    seen = episodes.known_keys(conn)
    files = sorted(cc.PROJECTS.glob("**/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    written = 0
    files_done = 0
    for f in files[:limit_files]:
        sid = f.stem
        for pt in decision_points(f):
            key = episodes.dedup_key(sid, pt.get("ts"), pt["user_action"])
            if key in seen:
                continue
            enriched = _enrich_qwen(pt) if enrich else {"situation": pt.get("prior_action"), "principle": None}
            rid = episodes.record(conn, {
                "ts": pt.get("ts"), "session_id": sid,
                "situation": enriched["situation"], "prior_action": pt.get("prior_action"),
                "user_action": pt["user_action"],
                "action_class": classify(pt["user_action"], pt.get("prior_tools")),
                "principle": enriched["principle"], "flagged": pt.get("flagged"),
                "source": "qwen"})
            if rid:
                written += 1
                seen.add(key)
        files_done += 1
    conn.commit()
    # embed the new episodes for retrieval (no-op if ollama/sqlite-vec down)
    from ambient.engine import semantic
    embedded = semantic.embed_episodes_pending(conn)
    return {"written": written, "files": files_done, "embedded": embedded,
            "summary": episodes.summary(conn)}
