"""Decision-point walker + deterministic action_class + qwen upkeep (qwen off → fallback)."""

import json

from ambient.judgment import extract
from ambient.store import episodes


def _write_transcript(path, turns):
    """turns = list of ('assistant', text, [tools]) | ('user', text)."""
    with path.open("w", encoding="utf-8") as f:
        for i, t in enumerate(turns):
            ts = f"2026-07-13T00:00:0{i}Z"
            if t[0] == "assistant":
                content = [{"type": "text", "text": t[1]}] + [
                    {"type": "tool_use", "name": n, "input": {}} for n in t[2]]
                f.write(json.dumps({"type": "assistant", "timestamp": ts,
                                    "message": {"role": "assistant", "content": content}}) + "\n")
            else:
                f.write(json.dumps({"type": "user", "timestamp": ts,
                                    "message": {"role": "user", "content": t[1]}}) + "\n")


def test_decision_points_walk(tmp_path):
    p = tmp_path / "sess.jsonl"
    _write_transcript(p, [
        ("assistant", "I refactored the parser and ran tests.", ["Edit", "Bash"]),
        ("user", "no wait, use the existing util instead"),          # decision point 1
        ("assistant", "Switched to the util.", ["Edit"]),
        ("user", "now commit it"),                                    # decision point 2
    ])
    pts = extract.decision_points(p)
    assert len(pts) == 2
    assert pts[0]["user_action"] == "no wait, use the existing util instead"
    assert "parser" in pts[0]["prior_action"] and "Edit" in pts[0]["prior_action"]
    assert pts[1]["user_action"] == "now commit it"


def test_walker_skips_session_openers_and_consecutive_prompts(tmp_path):
    # REGRESSION (evaluator): a the user prompt with NO prior AI turn is not a "next drive" and must be
    # skipped (else it collapses to an identical "no prior action" embedding and poisons retrieval).
    p = tmp_path / "sess.jsonl"
    _write_transcript(p, [
        ("user", "start: build the auth module"),          # session opener — NO prior AI → skip
        ("assistant", "Built the auth module.", ["Write"]),
        ("user", "now add tests"),                          # real decision point (has prior AI)
        ("user", "actually make them integration tests"),   # consecutive prompt — prior consumed → skip
    ])
    pts = extract.decision_points(p)
    assert len(pts) == 1
    assert pts[0]["user_action"] == "now add tests"
    assert "session start" not in pts[0]["prior_action"]


def test_classify():
    assert extract.classify("no, use the util instead") == "correct"
    assert extract.classify("scrap this and rebuild from scratch") == "rebuild"
    assert extract.classify("now commit it") == "commit"
    assert extract.classify("write a failing test first") == "reproduce"
    assert extract.classify("fan out subagents for each file") == "fan_out"
    assert extract.classify("yes") == "approve"
    assert extract.classify("what about the edge case?") == "question"
    assert extract.classify("run the tests and make sure it passes") == "verify"


def test_extract_end_to_end_qwen_off(store, tmp_path, monkeypatch):
    # point the walker at a fixture dir; ollama off → enrichment falls back, deterministic class stands
    p = tmp_path / "abc123.jsonl"
    _write_transcript(p, [
        ("assistant", "Built the thing.", ["Write"]),
        ("user", "no, that's the wrong approach, redo it flat"),
    ])
    monkeypatch.setattr(extract.cc, "PROJECTS", tmp_path)
    res = extract.extract(store, limit_files=10)
    assert res["written"] == 1
    row = episodes.all_episodes(store)[0]
    assert row["source"] == "qwen" and row["action_class"] in ("correct", "rebuild")
    assert row["user_action"].startswith("no, that's the wrong approach")
    assert row["situation"]                                          # fallback = prior_action, non-empty
