"""Driving-style detection: positive detectors, grounded aggregation, and the miner.

Everything here is model-free. Proves detectors fire on real transcript shapes, that
candidates carry measured evidence, and that the gates hold.
"""

import json

from ambient.corner.detectors import Session, ToolCall
from ambient.drive import detectors, mine
from ambient.store import styles


def _sess(sid, tools, prompts=()):
    """Build a Session with tool_calls in the given ORDER (idx matters for repro-before-fix)."""
    calls = []
    for i, (name, arg) in enumerate(tools, start=1):
        inp = {"file_path": arg} if name in ("Edit", "Write") else (
            {"command": arg} if name == "Bash" else {})
        calls.append(ToolCall(name, inp, i))
    return Session(session_id=sid, path="x", tool_calls=calls, user_prompts=list(prompts))


# --- reproduce-before-fix (the new positive detector) --------------------------------

def test_repro_good_when_test_runs_before_edit():
    s = _sess("s", [("Bash", "pytest -q tests/test_x.py"), ("Edit", "x.py")],
              prompts=["fix the failing parser bug"])
    assert detectors.outcome_reproduce_before_fix(s) == "good"


def test_repro_miss_when_edit_first_no_test():
    s = _sess("s", [("Edit", "x.py"), ("Bash", "git commit -m x")],
              prompts=["fix the crash in the parser"])
    assert detectors.outcome_reproduce_before_fix(s) == "miss"


def test_repro_na_without_fix_prompt():
    s = _sess("s", [("Bash", "pytest -q"), ("Edit", "x.py")],
              prompts=["add a new feature to the dashboard"])
    assert detectors.outcome_reproduce_before_fix(s) == "na"


def test_repro_na_without_code_edit():
    s = _sess("s", [("Bash", "pytest -q")], prompts=["fix the bug"])
    assert detectors.outcome_reproduce_before_fix(s) == "na"


# --- new Phase-3 detectors ----------------------------------------------------------

def test_research_before_build():
    good = _sess("s", [("Read", "a"), ("Grep", "b"), ("Glob", "c"), ("Edit", "x.py")])
    assert detectors.outcome_research_before_build(good) == "good"
    miss = _sess("s", [("Edit", "x.py")])
    assert detectors.outcome_research_before_build(miss) == "miss"
    na = _sess("s", [("Read", "a"), ("Read", "b")])  # no code edit
    assert detectors.outcome_research_before_build(na) == "na"


def test_checkpoint_with_tests():
    good = _sess("s", [("Edit", "a.py"), ("Bash", "pytest -q"), ("Edit", "b.py")])
    assert detectors.outcome_checkpoint_with_tests(good) == "good"
    miss = _sess("s", [("Bash", "pytest -q"), ("Edit", "a.py"), ("Edit", "b.py")])
    assert detectors.outcome_checkpoint_with_tests(miss) == "miss"
    na = _sess("s", [("Edit", "a.py"), ("Bash", "pytest -q")])  # <2 edits
    assert detectors.outcome_checkpoint_with_tests(na) == "na"


def test_incremental_commits():
    good = _sess("s", [("Edit", "a.py"), ("Edit", "b.py"), ("Edit", "c.py"),
                       ("Bash", "git commit -m x"), ("Bash", "git commit -m y")])
    assert detectors.outcome_incremental_commits(good) == "good"
    miss = _sess("s", [("Edit", "a.py"), ("Edit", "b.py"), ("Edit", "c.py"),
                       ("Bash", "git commit -m x")])
    assert detectors.outcome_incremental_commits(miss) == "miss"
    na = _sess("s", [("Edit", "a.py"), ("Bash", "git commit -m x")])  # <3 files
    assert detectors.outcome_incremental_commits(na) == "na"
    # a single commit + an --amend is ONE checkpoint, not incremental
    amend = _sess("s", [("Edit", "a.py"), ("Edit", "b.py"), ("Edit", "c.py"),
                        ("Bash", "git commit -m x"), ("Bash", "git commit --amend --no-edit")])
    assert detectors.outcome_incremental_commits(amend) == "miss"


def test_subagents_for_search():
    reads = [("Read", str(i)) for i in range(5)]
    good = _sess("s", reads + [("Agent", "")])
    assert detectors.outcome_subagents_for_search(good) == "good"
    miss = _sess("s", reads)
    assert detectors.outcome_subagents_for_search(miss) == "miss"
    na = _sess("s", [("Read", "a"), ("Read", "b")])  # not search-heavy
    assert detectors.outcome_subagents_for_search(na) == "na"


def test_dont_thrash():
    good = _sess("s", [], prompts=["build the parser feature end to end",
                                   "review the css layout on mobile", "deploy to railway now please"])
    assert detectors.outcome_dont_thrash(good) == "good"
    miss = _sess("s", [], prompts=["fix the parser bug now", "fix the parser bug please",
                                   "fix the parser bug again"])
    assert detectors.outcome_dont_thrash(miss) == "miss"
    na = _sess("s", [], prompts=["only two prompts here", "second one here"])
    assert detectors.outcome_dont_thrash(na) == "na"


# --- detector aggregation -> candidates ---------------------------------------------

def test_detector_candidate_emitted_above_gate():
    # Fabricate a tally where fan-out is "good" consistently across enough sessions.
    tally = {t.name: {"good": 0, "applicable": 0, "good_sessions": [], "instances": []}
             for t in detectors.STYLE_TECHNIQUES}
    tally["subagent-fan-out"] = {
        "good": 8, "applicable": 9,
        "good_sessions": [f"sess{i}" for i in range(8)],
        "instances": [{"session_id": "sess0", "evidence": "12 files, 3 Agent calls, plan=False"}],
    }
    cands = mine._detector_candidates(tally)
    fan = [c for c in cands if c["signature"] == "style:subagent-fan-out"]
    assert len(fan) == 1
    c = fan[0]
    assert c["kind"] == "style" and c["source"] == "detector"
    assert c["frequency"] == 8 and c["applicable_n"] == 9
    assert c["consistency"] == round(8 / 9, 3)
    assert c["effectiveness"] is None  # no invented composite
    assert c["evidence"]["metrics"]["consistency"] == c["consistency"]
    assert c["provenance"][0] == "sess0"


def test_detector_candidate_suppressed_below_gate():
    tally = {t.name: {"good": 0, "applicable": 0, "good_sessions": [], "instances": []}
             for t in detectors.STYLE_TECHNIQUES}
    # low consistency (2/9) — should be gated out even though applicable is high
    tally["verify-before-commit"] = {"good": 2, "applicable": 9,
                                     "good_sessions": ["a", "b"], "instances": []}
    assert mine._detector_candidates(tally) == []


# --- what_works source (measured lift) ----------------------------------------------

def _add_prompt(conn, text, edits_after=1, corrected=0, errors_after=0):
    conn.execute(
        "INSERT INTO code_prompts (session_id, project, ts, text, edits_after, "
        "commands_after, errors_after, corrected) VALUES ('s','p','t',?,?,0,?,?)",
        (text, edits_after, errors_after, corrected))


def test_what_works_candidate_from_measured_lift(store):
    # imperative, target-naming prompts that land edits → high effective rate;
    # vague questions that don't → low. Gives 'imperative=True' a positive lift.
    for i in range(10):
        _add_prompt(store, f"Refactor the parser in `mod{i}.py` to stream", edits_after=2)
    for i in range(10):
        _add_prompt(store, "what do you think we should maybe do here", edits_after=0, corrected=1)
    store.commit()
    cands = mine._what_works_candidates(store)
    sigs = [c["signature"] for c in cands]
    assert any("imperative-true" in s for s in sigs)
    c = next(c for c in cands if "imperative-true" in c["signature"])
    assert c["kind"] == "style" and c["source"] == "what_works"
    assert c["effectiveness"] > 0  # measured lift over baseline
    assert c["evidence"]["metrics"]["n"] >= mine.MIN_WW_N


# --- end-to-end miner over a tiny transcript dir -------------------------------------

def _write_jsonl(path, tools, prompts, cwd="/proj", sidechain=False):
    lines = []
    lines.append({"type": "user", "cwd": cwd, "isSidechain": sidechain,
                  "message": {"content": prompts[0] if prompts else "start"}})
    for p in prompts[1:]:
        lines.append({"type": "user", "message": {"content": p}})
    for name, arg in tools:
        inp = {"file_path": arg} if name in ("Edit", "Write") else (
            {"command": arg} if name == "Bash" else {})
        lines.append({"type": "assistant",
                      "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}})
    # pad to clear a low min-lines gate comfortably
    for _ in range(6):
        lines.append({"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}})
    path.write_text("\n".join(json.dumps(o) for o in lines))


def test_mine_end_to_end_produces_grounded_style_candidate(store, tmp_path):
    projects = tmp_path / "projects"
    proj = projects / "p"
    proj.mkdir(parents=True)
    # 6 sessions that each commit code AND run tests → verify-before-commit "good"
    for i in range(6):
        _write_jsonl(proj / f"s{i}.jsonl",
                     [("Edit", "mod.py"), ("Bash", "pytest -q"), ("Bash", "git commit -m x")],
                     prompts=["ship the change"])
    cands = mine.mine(store, projects=projects, min_lines=1)
    verify = [c for c in cands if c["signature"] == "style:verify-before-commit"]
    assert len(verify) == 1
    assert verify[0]["frequency"] == 6 and verify[0]["consistency"] == 1.0
    assert len(verify[0]["provenance"]) == 6

    # propose() inserts them and dedups on re-run
    ids = mine.propose(store, projects=projects, min_lines=1)
    assert ids
    assert mine.propose(store, projects=projects, min_lines=1) == []  # all dedup
    assert any(r["signature"] == "style:verify-before-commit"
               for r in styles.list_by_status(store, "proposed"))


def test_mcp_style_tools_end_to_end(store):
    # server tools connect via db.connect() → the same AMBIENT_DATA_DIR tmp DB the
    # `store` fixture set up, so a candidate inserted here is visible to the tools.
    from ambient.mcp import server
    styles.insert(store, {
        "signature": "style:verify-before-commit", "kind": "style", "source": "detector",
        "principle": "Run tests before committing.", "frequency": 18, "applicable_n": 20,
        "consistency": 0.9, "effectiveness": None,
        "evidence": {"metrics": {"good": 18}, "instances": [], "note": "18/20 sessions"},
        "provenance": ["a", "b"],
    })
    store.commit()

    listed = server.list_styles()["styles"]
    assert listed and listed[0]["signature"] == "style:verify-before-commit"
    sid = listed[0]["style_id"]

    full = server.get_style(sid)
    assert full["evidence"]["note"] == "18/20 sessions"

    # bad verdict is rejected, not applied
    assert server.grade_style(sid, "maybe")["applied"] is False

    # accept is the only path to accepted
    res = server.grade_style(sid, "yes", note=None)
    assert res["graded"] == "accept" and res["applied"] is True
    assert server.get_style(sid)["status"] == "accepted"
    assert server.list_styles(status="accepted")["styles"][0]["style_id"] == sid


def test_mine_excludes_sidechain_transcripts(store, tmp_path):
    projects = tmp_path / "projects"
    proj = projects / "p"
    proj.mkdir(parents=True)
    for i in range(6):
        _write_jsonl(proj / f"sub{i}.jsonl",
                     [("Edit", "mod.py"), ("Bash", "pytest -q"), ("Bash", "git commit -m x")],
                     prompts=["ship"], sidechain=True)
    cands = mine.mine(store, projects=projects, min_lines=1)
    assert [c for c in cands if c["source"] == "detector"] == []


# --- Phase 2: injection (my_styles / twin persona) + training seam -------------------

def _insert_and_grade(store, sig, verdict):
    sid = styles.insert(store, {
        "signature": sig, "kind": "style", "source": "detector",
        "principle": f"Do {sig}", "frequency": 10, "applicable_n": 12, "consistency": 0.83,
        "evidence": {"metrics": {}, "instances": [], "note": f"{sig} note"}, "provenance": [],
    })
    styles.grade(store, sid, verdict)
    store.commit()
    return sid


def test_my_styles_returns_only_accepted(store):
    from ambient.mcp import server
    _insert_and_grade(store, "style:kept", "accept")
    _insert_and_grade(store, "style:dropped", "reject")
    res = server.my_styles()
    sigs = {i["principle"] for i in res["driving_styles"]}
    assert "Do style:kept" in sigs
    assert "Do style:dropped" not in sigs
    assert res["n"] == 1


def test_twin_persona_includes_driving_styles(store):
    from ambient.engine import twin
    _insert_and_grade(store, "style:verify", "accept")
    persona = twin.compose_persona(store, task="ship a fix")
    assert "driving_styles" in persona
    assert any(d["principle"] == "Do style:verify" for d in persona["driving_styles"])


def test_export_training_emits_tagged_style_rows(store, tmp_path):
    from ambient.engine import learn
    _insert_and_grade(store, "style:kept", "accept")
    _insert_and_grade(store, "style:dropped", "reject")
    out = tmp_path / "corpus.jsonl"
    learn.export_training(store, out)
    style_recs = [json.loads(ln) for ln in out.read_text().splitlines()
                  if json.loads(ln)["kind"] == "style"]
    gold = {r["input"]["signature"]: r["label"]["accepted"]
            for r in style_recs if r["label"]["provenance"] == "gold"}
    assert gold["style:kept"] is True and gold["style:dropped"] is False
    assert all(r["label"]["confidence"] == 1.0 for r in style_recs
               if r["label"]["provenance"] == "gold")
    # a near-miss synthetic from the accepted style is present, tagged, and never accepted
    synth = [r for r in style_recs if r["label"]["provenance"] == "synthetic"]
    assert synth and all(r["label"]["accepted"] is False for r in synth)
