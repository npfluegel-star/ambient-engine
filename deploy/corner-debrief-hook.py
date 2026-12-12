#!/usr/bin/env python3
"""Claude Code Stop hook — The Corner debriefs the session you just finished.

On session end, hands the finished transcript to the brain, which runs the Corner's
detectors + reach-engine and returns at most ONE reach (the highest-rung thing you left
on the table). Shown as a system message — it does NOT feed the model or block the stop.

The Corner makes you *reach*: the first time a technique fires you get the full move; after
that you get the question and have to find it yourself. It fades as you internalize.

SAFETY: fail-open + fast. Any error, timeout, brain-down, or repeat-fire → NO output,
exit 0. Never blocks or slows a session. `stop_hook_active` guards against loops.
"""

import json
import sys
import urllib.request


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return
    # Don't re-run if we're already inside a Stop-hook continuation.
    if data.get("stop_hook_active"):
        return
    transcript = data.get("transcript_path")
    if not transcript:
        return
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:8765/corner/debrief",
            data=json.dumps({"transcript_path": transcript,
                             "session_id": data.get("session_id")}).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            res = json.load(resp)
    except Exception:
        return
    md = res.get("markdown")
    if md:
        # systemMessage surfaces to the user without feeding the model or blocking.
        print(json.dumps({"systemMessage": md}))


try:
    main()
except Exception:
    pass
sys.exit(0)
