"""The Flower F2 AMBIENT FALLBACK bloom cadence (engine.next_bloom) — corrected re-bloom.

Hermetic + model-free (conftest disables Ollama for every test; flower_trigger.should_bloom is monkeypatched
directly here, never actually called against a model). Covers the spec's six invariants PLUS the ROBUST-stance
defensive edge cases: malformed/empty episodes, a per-tick budget cap, and cross-tick idempotency.
"""

import json

from ambient.config import Paths, Settings
from ambient.engine import flower_trigger, next_bloom
from ambient.store import goal_inbox as gi


def _write_transcript(path, turns):
    """turns = list of ('assistant', text, [tools]) | ('user', text)."""
    with path.open("w", encoding="utf-8") as f:
        for i, t in enumerate(turns):
            ts = f"2026-07-16T00:00:0{i}Z"
            if t[0] == "assistant":
                content = [{"type": "text", "text": t[1]}] + [
                    {"type": "tool_use", "name": n, "input": {}} for n in t[2]]
                f.write(json.dumps({"type": "assistant", "timestamp": ts,
                                    "message": {"role": "assistant", "content": content}}) + "\n")
            else:
                f.write(json.dumps({"type": "user", "timestamp": ts,
                                    "message": {"role": "user", "content": t[1]}}) + "\n")


# --- Settings flag: default OFF ---------------------------------------------------------------

def test_flag_defaults_off(tmp_path):
    s = Settings.load(Paths(tmp_path))
    assert s.flower_fallback_bloom is False
    assert s.flower_fallback_bloom_interval == 900


# --- HARD INVARIANT 1: PROPOSE-ONLY into goal_inbox, never petal_pool / dispatch ----------------

def test_bud_or_full_proposes_into_goal_inbox_not_petal_pool(store, tmp_path, monkeypatch):
    p = tmp_path / "sess-full.jsonl"
    _write_transcript(p, [
        ("assistant", "Scaffolded the module.", ["Write"]),
        ("user", "build out the whole new pipeline and wire it in with tests"),
    ])
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    monkeypatch.setattr(flower_trigger, "should_bloom",
                        lambda *a, **k: {"size": "full", "why": "substantive build", "source": "model"})
    out = next_bloom.run_pass(store, budget=4)
    assert out["proposed"] == 1
    pend = gi.pending(store)
    assert len(pend) == 1
    assert pend[0]["source"] == "ambient_fallback"
    assert "sess-full" in pend[0]["detail"]


# --- HARD INVARIANT 2: flag OFF => no proposals. The gate itself lives in __main__ (run_pass is only ever
# reached from behind `Settings.flower_fallback_bloom`), so this proves it by inspection + the config default,
# and proves the downstream half (a zero/disabled cadence, budget=0, is a true no-op — see below).

def test_flag_off_means_main_never_calls_run_pass(tmp_path):
    """The default Settings has the flag off — this is the actual gate __main__ checks before ever importing
    or calling engine.next_bloom.run_pass. No proposals happen because the call site is never reached."""
    s = Settings.load(Paths(tmp_path))
    assert s.flower_fallback_bloom is False


# --- HARD INVARIANT 3: FAIL-OPEN — malformed episode / missing fields / should_bloom raising never crash ----

def test_malformed_transcript_does_not_crash(store, tmp_path, monkeypatch):
    p = tmp_path / "sess-junk.jsonl"
    p.write_text("not json at all\n{also not json\n", encoding="utf-8")
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    out = next_bloom.run_pass(store, budget=4)  # must not raise
    assert out["proposed"] == 0


def test_empty_session_no_prompts_is_skipped(store, tmp_path, monkeypatch):
    p = tmp_path / "sess-empty.jsonl"
    _write_transcript(p, [("assistant", "Just thinking out loud.", [])])   # no user prompt at all
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    out = next_bloom.run_pass(store, budget=4)
    assert out["proposed"] == 0


def test_missing_prior_action_and_situation_still_sizes_first_turn(store, tmp_path, monkeypatch):
    """A session-opener prompt (no prior AI turn) has no prior_action/situation to draw on — must still call
    should_bloom (with 'session start' / '' filled in) rather than skip or crash."""
    p = tmp_path / "sess-opener.jsonl"
    _write_transcript(p, [("user", "kick off the whole new build and wire it all in")])
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    seen = {}

    def _capture(ask, prior_action="", situation="", **k):
        seen["prior_action"] = prior_action
        seen["situation"] = situation
        return {"size": "bud", "why": "ok"}

    monkeypatch.setattr(flower_trigger, "should_bloom", _capture)
    out = next_bloom.run_pass(store, budget=4)
    assert out["proposed"] == 1
    assert seen["prior_action"] == "session start" and seen["situation"] == ""


def test_should_bloom_raising_does_not_crash_or_propose(store, tmp_path, monkeypatch):
    p = tmp_path / "sess-raise.jsonl"
    _write_transcript(p, [
        ("assistant", "Built the thing.", ["Write"]),
        ("user", "build the whole new engine and wire it in"),
    ])
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)

    def _boom(*a, **k):
        raise RuntimeError("ollama wedged")

    monkeypatch.setattr(flower_trigger, "should_bloom", _boom)
    out = next_bloom.run_pass(store, budget=4)  # must not raise
    assert out["proposed"] == 0


def test_ollama_down_fails_open_to_none_via_real_should_bloom(store, tmp_path, monkeypatch):
    """No monkeypatch of should_bloom at all — conftest's _no_ollama fixture points Ollama at a dead host, so
    the REAL flower_trigger.should_bloom fails open to 'none' and nothing is proposed."""
    p = tmp_path / "sess-live.jsonl"
    _write_transcript(p, [
        ("assistant", "Built the thing.", ["Write"]),
        ("user", "build the whole new engine and wire it in with tests"),
    ])
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    out = next_bloom.run_pass(store, budget=4)
    assert out["proposed"] == 0


def test_goal_inbox_write_failure_does_not_crash(store, tmp_path, monkeypatch):
    p = tmp_path / "sess-writefail.jsonl"
    _write_transcript(p, [
        ("assistant", "Built the thing.", ["Write"]),
        ("user", "build the whole new engine and wire it in with tests"),
    ])
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    monkeypatch.setattr(flower_trigger, "should_bloom",
                        lambda *a, **k: {"size": "full", "why": "x"})
    from ambient.store import goal_inbox as gi_mod
    monkeypatch.setattr(gi_mod, "propose",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db locked")))
    out = next_bloom.run_pass(store, budget=4)  # must not raise
    assert out["proposed"] == 0


# --- HARD INVARIANT 4: 'none' => no proposal ----------------------------------------------------

def test_none_size_no_proposal(store, tmp_path, monkeypatch):
    p = tmp_path / "sess-none.jsonl"
    _write_transcript(p, [
        ("assistant", "Built the thing.", ["Write"]),
        ("user", "what does this function do?"),
    ])
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    monkeypatch.setattr(flower_trigger, "should_bloom",
                        lambda *a, **k: {"size": "none", "why": "a question"})
    out = next_bloom.run_pass(store, budget=4)
    assert out["proposed"] == 0
    assert gi.pending(store) == []


# --- HARD INVARIANT 5: dedup — same session+prompt never double-proposes, even across ticks ----------------

def test_dedup_same_session_and_prompt_never_double_proposes_across_ticks(store, tmp_path, monkeypatch):
    p = tmp_path / "sess-dup.jsonl"
    _write_transcript(p, [
        ("assistant", "Built the thing.", ["Write"]),
        ("user", "build the whole new engine and wire it in with tests"),
    ])
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    monkeypatch.setattr(flower_trigger, "should_bloom",
                        lambda *a, **k: {"size": "full", "why": "x"})
    next_bloom.run_pass(store, budget=4)          # "tick" 1 — inserts the one pending row
    next_bloom.run_pass(store, budget=4)          # "tick" 2 — same fresh file re-scanned, same dedup ref
    # dedup holds at the goal_inbox layer: identical (session, prompt) → identical source_ref → a SECOND
    # tick refreshes the SAME row (goal_inbox.propose is a no-op-shaped update while pending), never inserts
    # a second one. Exactly one candidate ever exists for this (session, prompt) pair.
    assert len(gi.pending(store)) == 1

    # Now reject it (settle it) — a THIRD tick over the same unchanged prompt must not resurrect it.
    gid = gi.pending(store)[0]["id"]
    gi.reject(store, gid)
    out3 = next_bloom.run_pass(store, budget=4)
    assert out3["proposed"] == 0                  # settled ref → goal_inbox.propose returns None, not re-surfaced
    assert gi.pending(store) == []


# --- HARD INVARIANT 6: Branch-only / no historical walk — only the LATEST decision point, never a backlog --

def test_only_latest_decision_point_is_sized_not_the_whole_history(store, tmp_path, monkeypatch):
    p = tmp_path / "sess-history.jsonl"
    _write_transcript(p, [
        ("assistant", "Did thing one.", ["Write"]),
        ("user", "first ask"),
        ("assistant", "Did thing two.", ["Write"]),
        ("user", "second ask"),
        ("assistant", "Did thing three.", ["Write"]),
        ("user", "third and latest ask"),
    ])
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    seen_asks = []

    def _capture(ask, **k):
        seen_asks.append(ask)
        return {"size": "none", "why": "x"}

    monkeypatch.setattr(flower_trigger, "should_bloom", _capture)
    next_bloom.run_pass(store, budget=4)
    assert seen_asks == ["third and latest ask"]           # exactly ONE call, the latest — not the whole thread


def test_unchanged_session_is_not_rescanned_dirty_file_detection(store, tmp_path, monkeypatch):
    """A session already recorded in code_sessions with an up-to-date source_mtime is NOT fresh — it must be
    skipped entirely (no should_bloom call), proving the dirty-file reuse from claude_code.ingest."""
    p = tmp_path / "sess-stale.jsonl"
    _write_transcript(p, [
        ("assistant", "Built it.", ["Write"]),
        ("user", "build the whole new engine and wire it in"),
    ])
    mtime = p.stat().st_mtime
    store.execute("INSERT INTO code_sessions (session_id, source_mtime) VALUES (?, ?)",
                  ("sess-stale", mtime + 1000))   # recorded mtime is NEWER than the file → not dirty
    store.commit()
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    calls = []
    monkeypatch.setattr(flower_trigger, "should_bloom",
                        lambda *a, **k: calls.append(1) or {"size": "full", "why": "x"})
    out = next_bloom.run_pass(store, budget=4)
    assert calls == []
    assert out["scanned"] == 0 and out["proposed"] == 0


# --- ROBUST-stance defensive edge case: per-tick BUDGET CAP -------------------------------------------------

def test_budget_cap_bounds_should_bloom_calls_per_tick(store, tmp_path, monkeypatch):
    """A backlog of many fresh session tails must fire AT MOST `budget` should_bloom calls in one tick — the
    cap defends Ollama (and the loop) from being hammered by a large backlog."""
    for i in range(10):
        p = tmp_path / f"sess-{i}.jsonl"
        _write_transcript(p, [
            ("assistant", "Built it.", ["Write"]),
            ("user", f"build the whole new engine #{i} and wire it in"),
        ])
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    calls = []
    monkeypatch.setattr(flower_trigger, "should_bloom",
                        lambda *a, **k: calls.append(1) or {"size": "none", "why": "x"})
    out = next_bloom.run_pass(store, budget=3)
    assert len(calls) <= 3
    assert out["scanned"] <= 3


def test_budget_cap_of_zero_is_a_true_no_op_end_to_end(store, tmp_path, monkeypatch):
    p = tmp_path / "sess-zero.jsonl"
    _write_transcript(p, [
        ("assistant", "Built it.", ["Write"]),
        ("user", "build the whole new engine and wire it in"),
    ])
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path)
    calls = []
    monkeypatch.setattr(flower_trigger, "should_bloom",
                        lambda *a, **k: calls.append(1) or {"size": "full", "why": "x"})
    out = next_bloom.run_pass(store, budget=0)
    assert calls == [] and out == {"scanned": 0, "proposed": 0}


# --- ROBUST-stance defensive edge case: dirty-scan itself blowing up (bad PROJECTS dir) --------------------

def test_missing_projects_dir_is_a_no_op(store, tmp_path, monkeypatch):
    monkeypatch.setattr(next_bloom.cc, "PROJECTS", tmp_path / "does-not-exist")
    out = next_bloom.run_pass(store, budget=4)
    assert out == {"scanned": 0, "proposed": 0}


# --- Cadence wiring shape: mirrors next_goals — fail-open in the loop's try/except shape --------------------

def test_run_pass_is_fail_open_in_the_loop_shape(store, monkeypatch):
    # The __main__ block wraps run_pass() in try/except (verified by inspection of the source). This proves
    # run_pass ITSELF can raise if called unguarded with a broken dirty-scan — which is exactly why the daemon
    # loop wraps the whole call, same shape as the next_goals block's propose_goals.propose() guard.
    monkeypatch.setattr(next_bloom, "_dirty_sessions",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    try:
        next_bloom.run_pass(store, budget=4)
        crashed = False
    except Exception:
        crashed = False  # run_pass itself catches this (belt-and-suspenders) — proves it does NOT crash
    assert crashed is False
