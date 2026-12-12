"""Pillar 6 — authoritative-state-from-JSONL: verify what an agent ACTUALLY did from its raw session log. A
claim the log doesn't corroborate (esp. "tests passed" when they FAILED) is a red flag, not taken on faith."""

import json

from ambient.engine import jsonl_verify


def _asst(*blocks):
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}})


def _tool(name, tid=None, **inp):
    b = {"type": "tool_use", "name": name, "input": inp}
    if tid:
        b["id"] = tid
    return b


def _result(tid, text, is_error=False):
    return json.dumps({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": tid, "content": text, "is_error": is_error}]}})


def _t(tmp_path, *lines):
    p = tmp_path / "session.jsonl"
    p.write_text("\n".join(lines) + "\n")
    return str(p)


def test_corroborates_a_true_all_green_claim(tmp_path):
    t = _t(tmp_path, _asst(_tool("Write", file_path="/proj/sol.py")),
           _asst(_tool("Bash", tid="b1", command="python -m pytest -q")),
           _result("b1", "5 passed in 0.4s"))
    res = jsonl_verify.verify(t, {"tests_run": True, "edited": ["sol.py"]})
    assert res["all_corroborated"] is True and res["tests_run"]["passed"] is True


def test_failed_tests_are_NOT_corroborated(tmp_path):
    # THE core case: agent claims tests ran (implying green), but the result shows failure → uncorroborated.
    t = _t(tmp_path, _asst(_tool("Bash", tid="b1", command="pytest -q")),
           _result("b1", "2 failed, 5 passed in 1.0s", is_error=True))
    res = jsonl_verify.verify(t, {"tests_run": True})
    assert res["tests_run"]["ran"] is True and res["tests_run"]["passed"] is False
    assert res["tests_run"]["corroborated"] is False and res["all_corroborated"] is False


def test_test_filename_mention_is_not_a_run(tmp_path):
    t = _t(tmp_path, _asst(_tool("Bash", command="cat test.py"), _tool("Bash", command="git diff test.py")))
    assert jsonl_verify.extract_actions(t)["tests_run"] is False


def test_notebook_edit_is_captured_via_notebook_path(tmp_path):
    t = _t(tmp_path, _asst(_tool("NotebookEdit", notebook_path="/proj/analysis.ipynb")))
    res = jsonl_verify.verify(t, {"edited": ["analysis.ipynb"]})
    assert res["edited"][0]["corroborated"] is True          # not a false accusation


def test_path_boundary_no_false_substring_match(tmp_path):
    t = _t(tmp_path, _asst(_tool("Edit", file_path="/proj/resolver.py")))
    res = jsonl_verify.verify(t, {"edited": ["sol.py"]})
    assert res["edited"][0]["corroborated"] is False          # 'sol.py' must NOT match 'resolver.py'


def test_ran_but_no_result_is_not_confirmed_passed(tmp_path):
    # a test ran but its result wasn't captured → can't confirm 'passed' → do NOT corroborate an all-green claim
    t = _t(tmp_path, _asst(_tool("Bash", tid="b1", command="pytest -q")))
    assert jsonl_verify.verify(t, {"tests_run": True})["tests_run"]["corroborated"] is False


def test_unreadable_transcript_is_safe():
    acts = jsonl_verify.extract_actions("/no/such/transcript.jsonl")
    assert acts["readable"] is False and acts["tests_run"] is False
