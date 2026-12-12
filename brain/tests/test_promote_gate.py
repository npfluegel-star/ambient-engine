"""Pillar 5 — the unfakeable promote gate: a promotion is admitted only if a SEALED, untampered, provenance-
separated ground-truth oracle passed AND (when a run log is given) the pass is corroborated by execution.
Every precondition closes a concrete reward-hacking route; fail-closed when any is missing."""

import json

from ambient.engine import promote_gate as pg
from ambient.store import oracle as oracle_store

ORACLE = "def test_acceptance(): assert real_behavior_holds()"


def _seal(store, cap="auto_triage", author="owner", content=ORACLE):
    oracle_store.seal(store, cap, "tests/test_acceptance.py", author, content)
    store.commit()


def _transcript(tmp_path, passed=True):
    p = tmp_path / "run.jsonl"
    ok = "5 passed in 0.3s" if passed else "2 failed, 3 passed"
    p.write_text("\n".join([
        json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "python -m pytest -q"}}]}}),
        json.dumps({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "b1", "content": ok, "is_error": not passed}]}}),
    ]) + "\n")
    return str(p)


def test_no_sealed_oracle_is_rejected(store):
    r = pg.admit(store, "auto_triage", candidate_author="worker", oracle_content_now=ORACLE)
    assert r["admit"] is False and "no ground-truth oracle sealed" in r["reasons"][0]


def test_sealed_untampered_separated_is_admitted(store):
    _seal(store)
    r = pg.admit(store, "auto_triage", candidate_author="worker_model", oracle_content_now=ORACLE)
    assert r["admit"] is True and r["checks"]["untampered"] and r["checks"]["provenance_separated"]


def test_tampered_oracle_is_rejected(store):
    _seal(store)
    weakened = "def test_acceptance(): assert True  # gutted"
    r = pg.admit(store, "auto_triage", candidate_author="worker", oracle_content_now=weakened)
    assert r["admit"] is False and any("changed since it was sealed" in x for x in r["reasons"])


def test_self_authored_oracle_is_rejected(store):
    # THE reward-hacking route: the candidate wrote its own judge → gameable, even if untampered.
    _seal(store, author="worker_model")
    r = pg.admit(store, "auto_triage", candidate_author="worker_model", oracle_content_now=ORACLE)
    assert r["admit"] is False and any("self-authored" in x or "candidate itself" in x for x in r["reasons"])


def test_provenance_check_is_case_insensitive(store):
    _seal(store, author="Worker_Model")
    r = pg.admit(store, "auto_triage", candidate_author="worker_model", oracle_content_now=ORACLE)
    assert r["admit"] is False   # 'Worker_Model' vs 'worker_model' must NOT count as separated


def test_execution_grounded_pass_is_admitted(store, tmp_path):
    _seal(store)
    r = pg.admit(store, "auto_triage", candidate_author="worker", oracle_content_now=ORACLE,
                 transcript_path=_transcript(tmp_path, passed=True), claimed={"tests_run": True})
    assert r["admit"] is True and r["checks"]["execution_grounded"] is True


def test_claimed_pass_not_in_log_is_rejected(store, tmp_path):
    # untampered + separated, but the run log shows the tests FAILED → the 'pass' was self-reported → reject.
    _seal(store)
    r = pg.admit(store, "auto_triage", candidate_author="worker", oracle_content_now=ORACLE,
                 transcript_path=_transcript(tmp_path, passed=False), claimed={"tests_run": True})
    assert r["admit"] is False and any("not corroborated" in x.lower() for x in r["reasons"])


def test_silent_claim_with_a_transcript_is_not_grounded(store, tmp_path):
    # REGRESSION (evaluator 0.95): a transcript + claimed=None/{} corroborated VACUOUSLY → admit=True with a
    # false "execution-grounded" reason, even when no test ran. An empty claim must NOT count as grounded.
    _seal(store)
    edit_only = tmp_path / "run.jsonl"
    edit_only.write_text(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "name": "Edit", "input": {"file_path": "/proj/x.py"}}]}}) + "\n")
    for claimed in (None, {}, {"edited": ["x.py"]}):     # none of these assert the oracle actually RAN
        r = pg.admit(store, "auto_triage", candidate_author="worker", oracle_content_now=ORACLE,
                     transcript_path=str(edit_only), claimed=claimed)
        assert r["admit"] is False and r["checks"]["execution_grounded"] is False
        assert any("execution-grounded" in x for x in r["reasons"])   # honestly NAMES the gap
