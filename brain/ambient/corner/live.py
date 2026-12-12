"""The Corner — live coach (Ship 2).

Mid-build nudges for the two *live*-tier techniques, fired at the teachable moment
instead of session-end:

- **verify-before-commit** — `PreToolUse` on a `git commit`: intercept the instant before
  you commit code you never verified this session.
- **subagent-fan-out** — `PostToolUse` on Edit/Write: fire the moment a wide change crosses
  the (validated) threshold in one linear thread.

Non-blocking (surfaces to the user via systemMessage, never feeds the model or blocks the
tool). One nudge per technique per session (rate-limited via `live_fired`), which also
de-dups with the session-end debrief. Shares the reach-engine + state + kill switch with
Ship 1, so "make me reach" and fade behave identically across surfaces.
"""

from __future__ import annotations

from .detectors import _TEST_RE, _is_code, _touched_test_file, d_fan_out
from .parse import parse_session
from .playbook import PLAYBOOK
from .reach import advance
from .state import CornerState, is_muted, load_mute


def _candidate(event: str, tool_name: str, tool_input: dict | None) -> str | None:
    """Which technique (if any) this tool call could trigger — cheap, no parsing."""
    ti = tool_input or {}
    if event == "PreToolUse" and tool_name == "Bash" and "git commit" in (ti.get("command") or ""):
        return "verify-before-commit"
    if event == "PostToolUse" and tool_name in ("Edit", "Write"):
        return "subagent-fan-out"
    return None


def _render(name: str, delivery: str, evidence: str) -> str:
    t = PLAYBOOK[name]
    if delivery == "reveal":
        body = t.live_reveal or t.reveal
    else:
        body = t.live_reach or t.reach
    return f"🥊 {body.format(evidence=evidence)}"


def live_check(transcript_path: str, event: str, tool_name: str,
               tool_input: dict | None, session_id: str,
               db_path=None, mute: dict | None = None) -> str | None:
    """Returns a terse nudge markdown, or None to stay quiet."""
    mute = mute if mute is not None else load_mute()
    if mute.get("global"):
        return None
    tech = _candidate(event, tool_name, tool_input)
    if not tech or is_muted(tech, mute):
        return None

    store = CornerState(db_path)
    try:
        if store.live_fired(session_id, tech):     # already nudged this technique this session
            return None
        session = parse_session(transcript_path)
        if session.is_sidechain:
            return None

        if tech == "subagent-fan-out":
            sig = d_fan_out(session)                # same validated threshold as the debrief
            if not sig:
                return None
            evidence = sig.evidence
        else:  # verify-before-commit, evaluated *before* the pending commit lands
            code = [f for f in session.files_edited if _is_code(f)]
            if not code:
                return None
            tested = (any(_TEST_RE.search(c) for _, c in session.bash_commands)
                      or _touched_test_file(session.files_edited))
            if tested:
                return None
            evidence = f"{len(code)} code files, 0 tests this session"

        cur = store.get(tech)
        dec = advance(cur, "miss")
        store.put(tech, state=dec.state, exposures=dec.exposures,
                  reaches=dec.reaches, good_streak=dec.good_streak)
        store.log_fire(session_id, tech, "miss", "live-" + dec.delivery)
        return _render(tech, dec.delivery, evidence)
    finally:
        store.close()
