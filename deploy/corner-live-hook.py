#!/usr/bin/env python3
"""Claude Code PreToolUse/PostToolUse hook — The Corner nudges you mid-build.

Fires at the teachable moment for the two live-tier techniques:
- PreToolUse on a `git commit` -> verify-before-commit (before you ship unverified).
- PostToolUse on Edit/Write    -> subagent-fan-out (when a wide change crosses threshold).

Shown as a system message: it does NOT feed the model or block the tool. One nudge per
technique per session. SAFETY: fail-open + fast — cheaply filters irrelevant tool calls
locally (no brain round-trip) and on any error/timeout emits nothing, exit 0.
"""

import json
import sys
import urllib.request


def _relevant(event: str, tool: str, tin: dict) -> bool:
    if event == "PreToolUse" and tool == "Bash":
        return "git commit" in (tin.get("command") or "")
    if event == "PostToolUse" and tool in ("Edit", "Write"):
        return True
    return False


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    event = data.get("hook_event_name") or ""
    tool = data.get("tool_name") or ""
    tin = data.get("tool_input") or {}
    transcript = data.get("transcript_path")
    session_id = data.get("session_id")
    # Cheap local gate so we don't round-trip the brain on every Read/Grep/etc.
    if not transcript or not session_id or not _relevant(event, tool, tin):
        return
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:8765/corner/live",
            data=json.dumps({"transcript_path": transcript, "event": event,
                             "tool_name": tool, "tool_input": tin,
                             "session_id": session_id}).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            res = json.load(resp)
    except Exception:
        return
    md = res.get("markdown")
    if md:
        print(json.dumps({"systemMessage": md}))


try:
    main()
except Exception:
    pass
sys.exit(0)
