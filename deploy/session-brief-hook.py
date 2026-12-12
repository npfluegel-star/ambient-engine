#!/usr/bin/env python3
"""Claude Code SessionStart hook — Ambient briefs Claude on the project you open.

Resolves the project from the session cwd and injects a short brief (where you left
off, recent velocity, your effective-prompt reminder) so every session starts with
your history for that repo.

The brief's CONTENT is assembled server-side by `engine/code.brief` — this file stays a
thin, fail-open client on purpose (no brain import, no DB open, 1s timeout). Two of its
lines exist to kill orphaned work, and BOTH are silent when there is nothing to say:
  🌸  a flower item is merge-ready, or blocked on an unsealed oracle  (engine/code._flower_merge_line)
  🌱  flower work-items are stranded `pending`                        (engine/code._flower_pending_line)
Adding them here instead would cost the hook its speed and its fail-open guarantee.

SAFETY: fail-open + fast. Any error, timeout, or brain-down path → NO output, exit 0.
Never blocks or slows a session.
"""

import json
import os
import sys
import urllib.request


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    cwd = data.get("cwd") or os.getcwd()
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:8765/brief",
            data=json.dumps({"cwd": cwd}).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            res = json.load(resp)
    except Exception:
        return
    md = res.get("markdown")
    if md:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": md}}))


try:
    main()
except Exception:
    pass
sys.exit(0)
