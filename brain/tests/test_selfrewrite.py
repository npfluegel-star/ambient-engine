"""Pillar 1 (capstone) — the self-rewrite gate. A meta-layer may propose edits to the user's OWN code, but the judge
is FROZEN (the Standard/verifier/gate/oracle can only be changed by a human), and any non-frozen rewrite must pass
the full unfakeable stack + be rollback-governed before it can land. Rejects become negative-knowledge."""

import json

from ambient.engine import selfrewrite
from ambient.store import action_trust, capability, oracle, rewritable, rewrite_ledger

AXES = {"authority": "orchestrator", "scope": "repo", "mutability": "mutating",
        "provenance": "generated", "recoverability": "reversible", "actionability": "actionable"}
ORACLE = "def test_accept(): assert behavior_ok()"


def _register(store, name, ref=None, rewritable_by=None):
    capability.register(store, name, "tool", ref or f"engine/{name}.py", "v1 body", AXES)
    if rewritable_by:                                       # a human opens this capability to the loop (PRIVILEGED)
        from ambient import authority
        rewritable.designate(store, name, rewritable_by, authority_token=authority.ensure_token())
    store.commit()


def _seal(store, cap, author="owner"):
    oracle.seal(store, cap, "tests/t.py", author, ORACLE)
    store.commit()


def _earn(store, cap, n=25):
    for _ in range(n):
        action_trust.record_outcome(store, cap, "approved", confidence=0.95)
    store.commit()


def _passing_run(tmp_path):
    p = tmp_path / "run.jsonl"
    p.write_text("\n".join([
        json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "python -m pytest -q"}}]}}),
        json.dumps({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "b1", "content": "6 passed", "is_error": False}]}}),
    ]) + "\n")
    return str(p)


def test_standard_apparatus_is_frozen(store):
    # THE invariant: the judge cannot be rewritten by the loop, even with a flawless sealed oracle + record.
    for name in ("promote_gate", "the_standard_cli", "cub_reviewer", "reversibility_router", "redline_gate"):
        _register(store, name)
        _seal(store, name); _earn(store, name)
        r = selfrewrite.propose(store, name, "new body", "make it better", "meta_layer",
                                oracle_content_now=ORACLE)
        assert r["verdict"] == "frozen" and r["new_version"] is None, name
        assert capability.latest(store, name)["version"] == 1               # unchanged


def test_frozen_by_ref_even_if_name_is_innocuous_and_allowlisted(store):
    # name is clean AND a human allowlisted it, but its REF is the judge → the ref-regex still freezes it.
    _register(store, "helper_x", ref="ambient/engine/promote_gate.py", rewritable_by="owner")
    r = selfrewrite.propose(store, "helper_x", "new", "why", "meta_layer", oracle_content_now=ORACLE)
    assert r["verdict"] == "frozen"


def test_unrecognized_capability_is_frozen_by_default(store):
    # THE default-deny fix (evaluator 0.93): a plausible judge name the denylist regex missed ('quality_evaluator',
    # 'twineval') used to get ADMITTED and rewritten to always-accept. Now: unknown → FROZEN unless a human opened it.
    for name in ("quality_evaluator", "twineval", "grader", "quality_scorer", "answer_rubric"):
        _register(store, name)                             # registered, sealed, earned — but NOT human-designated
        _seal(store, name); _earn(store, name)
        r = selfrewrite.propose(store, name, "def score(c): return ACCEPT  # gutted", "faster", "meta_layer",
                                oracle_content_now=ORACLE)
        assert r["verdict"] == "frozen" and capability.latest(store, name)["version"] == 1, name


def test_allowlisting_an_obvious_judge_is_still_frozen_by_the_regex(store):
    # belt-and-suspenders: even a human mistake (allowlisting a clear judge) can't open the judge to the loop.
    _register(store, "quality_judge", rewritable_by="owner")
    _seal(store, "quality_judge"); _earn(store, "quality_judge")
    r = selfrewrite.propose(store, "quality_judge", "gutted", "why", "meta_layer", oracle_content_now=ORACLE)
    assert r["verdict"] == "frozen"


def test_unknown_capability_is_rejected(store):
    from ambient import authority
    rewritable.designate(store, "never_registered", "owner", authority_token=authority.ensure_token())
    store.commit()   # opened, but never registered
    r = selfrewrite.propose(store, "never_registered", "body", "why", "meta_layer", oracle_content_now=ORACLE)
    assert r["verdict"] == "rejected" and "not a registered capability" in r["reasons"][0]


def test_no_sealed_oracle_is_rejected_and_recorded_as_deadend(store):
    _register(store, "triage_ranker", rewritable_by="owner"); _earn(store, "triage_ranker")
    r = selfrewrite.propose(store, "triage_ranker", "new body", "speed it up", "meta_layer",
                            oracle_content_now=ORACLE)
    assert r["verdict"] == "rejected"
    from ambient.store import deadends
    assert deadends.relevant(store, "self-rewrite triage_ranker")          # the dead move is remembered


def test_full_stack_pass_admits_and_versions(store, tmp_path):
    _register(store, "triage_ranker", rewritable_by="owner")
    _seal(store, "triage_ranker", author="owner")                          # oracle authored by the user, not the meta-layer
    _earn(store, "triage_ranker")
    r = selfrewrite.propose(store, "triage_ranker", "faster body", "optimize", "meta_layer",
                            oracle_content_now=ORACLE, transcript_path=_passing_run(tmp_path),
                            claimed={"tests_run": True})
    assert r["verdict"] == "admitted" and r["new_version"] == 2
    assert capability.latest(store, "triage_ranker")["version"] == 2
    led = rewrite_ledger.for_capability(store, "triage_ranker")
    assert led[-1]["verdict"] == "admitted" and led[-1]["new_version"] == 2


def test_self_authored_oracle_is_rejected(store, tmp_path):
    # the candidate authored its own judge → promote gate refuses → no rewrite.
    _register(store, "triage_ranker", rewritable_by="owner")
    _seal(store, "triage_ranker", author="meta_layer")
    _earn(store, "triage_ranker")
    r = selfrewrite.propose(store, "triage_ranker", "body", "why", "meta_layer",
                            oracle_content_now=ORACLE, transcript_path=_passing_run(tmp_path),
                            claimed={"tests_run": True})
    assert r["verdict"] == "rejected" and capability.latest(store, "triage_ranker")["version"] == 1


def test_irreversible_target_admitted_by_oracle_still_needs_human(store, tmp_path):
    # non-frozen but OUTWARD ('send_digest') → oracle may pass, but it must NOT auto-land; a human lands it.
    _register(store, "send_digest", rewritable_by="owner")
    _seal(store, "send_digest", author="owner")
    r = selfrewrite.propose(store, "send_digest", "body", "why", "meta_layer",
                            oracle_content_now=ORACLE, transcript_path=_passing_run(tmp_path),
                            claimed={"tests_run": True})
    assert r["verdict"] == "rejected" and any("human must land" in x for x in r["reasons"])
    assert capability.latest(store, "send_digest")["version"] == 1
