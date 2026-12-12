"""The Corner — detectors, outcomes, reach-engine, and session debrief."""

import json

from ambient.corner.playbook import PLAYBOOK


def test_fanout_technique_encodes_read_write_asymmetry():
    """LAW 3: the fan-out nudge must teach parallelize-reads / linearize-dependent-writes, not just
    'fan out everything' — so the ceiling can't push the user into the conflicting-parallel-writes trap."""
    t = PLAYBOOK["subagent-fan-out"]
    for text in (t.reveal.lower(), t.live_reveal.lower()):
        assert "independent" in text
        assert "one writer" in text or "linear" in text     # dependent writes stay single-threaded
        assert "shared" in text or "non-overlapping" in text

from ambient.corner.debrief import process_session
from ambient.corner.detectors import Session, ToolCall, detect
from ambient.corner.outcomes import outcomes
from ambient.corner.reach import INTERNALIZE_K, advance
from ambient.corner.state import CornerState


def sess(sid="s1", edits=(), bash=(), agents=0, prompts=(), plan=False, exitplan=False,
         sidechain=False):
    calls = []
    i = 0
    for fp in edits:
        i += 1
        calls.append(ToolCall("Edit", {"file_path": fp}, i))
    for cmd in bash:
        i += 1
        calls.append(ToolCall("Bash", {"command": cmd}, i))
    for _ in range(agents):
        i += 1
        calls.append(ToolCall("Agent", {}, i))
    if exitplan:
        i += 1
        calls.append(ToolCall("ExitPlanMode", {}, i))
    return Session(session_id=sid, path="x", is_sidechain=sidechain, tool_calls=calls,
                   user_prompts=list(prompts),
                   permission_modes=(["plan"] if plan else []))


# --- detectors ----------------------------------------------------------------

def test_fanout_fires_on_wide_brute_force():
    s = sess(edits=[f"a{i}.py" for i in range(10)])
    names = {sig.technique for sig in detect(s)}
    assert "subagent-fan-out" in names


def test_fanout_silent_when_subagents_used():
    s = sess(edits=[f"a{i}.py" for i in range(10)], agents=3)
    assert "subagent-fan-out" not in {sig.technique for sig in detect(s)}


def test_fanout_silent_under_plan_mode():
    s = sess(edits=[f"a{i}.py" for i in range(10)], plan=True)
    assert "subagent-fan-out" not in {sig.technique for sig in detect(s)}


def test_verify_fires_on_untested_commit():
    s = sess(edits=["m.py"], bash=["git commit -m x"])
    assert "verify-before-commit" in {sig.technique for sig in detect(s)}


def test_verify_silent_when_tested():
    s = sess(edits=["m.py"], bash=["uv run pytest -q", "git commit -m x"])
    assert "verify-before-commit" not in {sig.technique for sig in detect(s)}


def test_verify_recognizes_node_test_harness():
    # regression: naive pytest-only detection false-fired on node --test sessions
    s = sess(edits=["m.js"], bash=["node --test test/x.test.js", "git commit -m x"])
    assert "verify-before-commit" not in {sig.technique for sig in detect(s)}


def test_build_an_eval_fires_on_behavior_change_without_eval():
    s = sess(edits=["ranking.py", "model.py"], bash=["python run.py"])
    assert "build-an-eval" in {sig.technique for sig in detect(s)}


def test_build_an_eval_silent_when_eval_present():
    s = sess(edits=["ranking.py", "model.py"], bash=["python eval_ranking.py"])
    assert "build-an-eval" not in {sig.technique for sig in detect(s)}


def test_stop_flogging_fires_on_repeated_prompts():
    p = "make the parser handle nested arrays please"
    s = sess(prompts=[p, p + " now", p + " again"])
    assert "stop-flogging-a-stuck-model" in {sig.technique for sig in detect(s)}


# --- outcomes -----------------------------------------------------------------

def test_outcomes_good_miss_na():
    good = sess(edits=[f"a{i}.py" for i in range(10)], agents=2)
    miss = sess(edits=[f"a{i}.py" for i in range(10)])
    na = sess(edits=["a.py"])
    assert outcomes(good)["subagent-fan-out"] == "good"
    assert outcomes(miss)["subagent-fan-out"] == "miss"
    assert outcomes(na)["subagent-fan-out"] == "na"


# --- reach-engine -------------------------------------------------------------

def test_reach_teaches_then_withholds():
    cur = {"state": "unseen", "exposures": 0, "reaches": 0, "good_streak": 0}
    d1 = advance(cur, "miss")
    assert d1.delivery == "reveal" and d1.state == "exposed"
    d2 = advance({**cur, "state": d1.state, "exposures": d1.exposures}, "miss")
    assert d2.delivery == "reach" and d2.state == "reaching"


def test_reach_internalizes_after_streak():
    cur = {"state": "reaching", "exposures": 1, "reaches": 2, "good_streak": 0}
    for _ in range(INTERNALIZE_K - 1):
        cur = _apply(cur, advance(cur, "good"))
        assert cur["state"] == "reaching"
    cur = _apply(cur, advance(cur, "good"))
    assert cur["state"] == "internalized"


def test_reach_regression_reopens():
    cur = {"state": "internalized", "exposures": 1, "reaches": 3, "good_streak": 5}
    d = advance(cur, "miss")
    assert d.delivery == "reach" and d.state == "reaching"


def _apply(cur, dec):
    return {"state": dec.state, "exposures": dec.exposures, "reaches": dec.reaches,
            "good_streak": dec.good_streak}


# --- debrief ------------------------------------------------------------------

def _store(tmp_path):
    return CornerState(tmp_path / "corner.sqlite")


def test_debrief_delivers_one_reach_highest_rung(tmp_path):
    # a session that misses fan-out (r4) AND verify (r3): only the higher rung speaks
    s = sess(edits=[f"a{i}.py" for i in range(10)], bash=["git commit -m x"])
    st = _store(tmp_path)
    msg = process_session(s, st)
    assert msg and "subagent-fan-out" in msg and "verify-before-commit" not in msg
    st.close()


def test_debrief_is_idempotent(tmp_path):
    s = sess(edits=[f"a{i}.py" for i in range(10)])
    st = _store(tmp_path)
    assert process_session(s, st) is not None
    assert process_session(s, st) is None  # second pass on same session: silent
    st.close()


def test_debrief_respects_mute(tmp_path):
    s = sess(edits=[f"a{i}.py" for i in range(10)])
    st = _store(tmp_path)
    assert process_session(s, st, mute={"global": False, "techniques": ["subagent-fan-out"]}) is None
    st.close()


def test_debrief_global_off(tmp_path):
    s = sess(edits=[f"a{i}.py" for i in range(10)])
    st = _store(tmp_path)
    assert process_session(s, st, mute={"global": True, "techniques": []}) is None
    st.close()


def test_good_alone_never_silences_uncoached_technique(tmp_path):
    # a technique the user always does right must stay armed (unseen), never auto-fade —
    # else it goes quiet before ever teaching him and never shows up in a session.
    st = _store(tmp_path)
    for i in range(INTERNALIZE_K + 2):
        good = sess(sid=f"g{i}", edits=[f"a{j}.py" for j in range(10)], agents=2)
        assert process_session(good, st) is None  # good => silent
    assert st.get("subagent-fan-out")["state"] == "unseen"  # still armed
    st.close()


def test_debrief_internalizes_only_after_coaching(tmp_path):
    # miss once (coach), then K clean goods => fades to internalized
    st = _store(tmp_path)
    miss = sess(sid="m0", edits=[f"a{j}.py" for j in range(10)])
    assert process_session(miss, st) is not None       # taught (reveal)
    for i in range(INTERNALIZE_K):
        good = sess(sid=f"g{i}", edits=[f"a{j}.py" for j in range(10)], agents=2)
        assert process_session(good, st) is None
    assert st.get("subagent-fan-out")["state"] == "internalized"
    st.close()


# --- live coach (Ship 2) ------------------------------------------------------

def _transcript(path, edits=(), bash=()):
    with open(path, "w") as fh:
        for fp in edits:
            fh.write(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": fp}}]}}) + "\n")
        for cmd in bash:
            fh.write(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": cmd}}]}}) + "\n")
    return str(path)


def _live(**kw):
    from ambient.corner.live import live_check
    return live_check(**kw)


def test_live_fanout_fires_when_wide(tmp_path):
    t = _transcript(tmp_path / "t.jsonl", edits=[f"a{i}.py" for i in range(9)])
    msg = _live(transcript_path=t, event="PostToolUse", tool_name="Edit",
                tool_input={"file_path": "a8.py"}, session_id="L1",
                db_path=tmp_path / "c.sqlite")
    assert msg and "fan out" in msg.lower()


def test_live_verify_fires_before_commit(tmp_path):
    t = _transcript(tmp_path / "t.jsonl", edits=["m.py"])
    msg = _live(transcript_path=t, event="PreToolUse", tool_name="Bash",
                tool_input={"command": "git commit -m x"}, session_id="L2",
                db_path=tmp_path / "c.sqlite")
    assert msg and "commit" in msg.lower()


def test_live_silent_when_tested(tmp_path):
    t = _transcript(tmp_path / "t.jsonl", edits=["m.py"], bash=["uv run pytest -q"])
    msg = _live(transcript_path=t, event="PreToolUse", tool_name="Bash",
                tool_input={"command": "git commit -m x"}, session_id="L3",
                db_path=tmp_path / "c.sqlite")
    assert msg is None


def test_live_rate_limited_once_per_session(tmp_path):
    t = _transcript(tmp_path / "t.jsonl", edits=[f"a{i}.py" for i in range(9)])
    db = tmp_path / "c.sqlite"
    kw = dict(transcript_path=t, event="PostToolUse", tool_name="Edit",
              tool_input={"file_path": "a8.py"}, session_id="L4", db_path=db)
    assert _live(**kw) is not None
    assert _live(**kw) is None  # second edit, same session/technique: quiet


def test_live_respects_global_off(tmp_path):
    t = _transcript(tmp_path / "t.jsonl", edits=[f"a{i}.py" for i in range(9)])
    msg = _live(transcript_path=t, event="PostToolUse", tool_name="Edit",
                tool_input={"file_path": "a8.py"}, session_id="L5",
                db_path=tmp_path / "c.sqlite", mute={"global": True, "techniques": []})
    assert msg is None


def test_live_dedups_with_debrief(tmp_path):
    # fan-out coached LIVE this session => the session-end debrief stays silent on it
    db = tmp_path / "c.sqlite"
    t = _transcript(tmp_path / "t.jsonl", edits=[f"a{i}.py" for i in range(9)])
    assert _live(transcript_path=t, event="PostToolUse", tool_name="Edit",
                 tool_input={"file_path": "a8.py"}, session_id="D9", db_path=db) is not None
    st = CornerState(db)
    s = sess(sid="D9", edits=[f"a{i}.py" for i in range(9)])
    assert process_session(s, st) is None  # already coached live -> no debrief repeat
    st.close()
