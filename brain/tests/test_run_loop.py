"""Phase 1 of the Autonomous Loop — the work-item DAG (store/run.py) + the driver policy (engine/loop.py). The DAG
must gate readiness on dependencies and resume from the DB; the policy must check the Phase-0 breakers FIRST and only
mark an item done on real verification (cascade AND affirmative critic), escalating meaningful branches."""

import pytest

from ambient.engine import budget, loop
from ambient.store import brace as brace_store, run as run_store, checkpoint_ledger

_PASS = ({"passed": True}, {"verdict": "pass", "confidence": 0.9})     # cascade_result, critic_verdict
_FAIL = ({"passed": False}, {"verdict": "fail"})
_PROV = {"built_by": "builder-a", "scored_by": "critic-b"}            # independent provenance (builder != scorer)


def _plan(store, run_id="r1"):
    brace_store.set_brace(store, run_id, "improve ambient")
    return run_store.add_plan(store, run_id, [
        {"key": "a", "title": "build store", "detail": "..."},
        {"key": "b", "title": "build engine", "deps": ["a"]},
        {"key": "c", "title": "wire mcp", "deps": ["a", "b"]},
    ])


# --- DAG: dependency-gated ready-set + resume ------------------------------------------------------
def test_add_plan_resolves_dep_keys_to_ids(store):
    ids = _plan(store)
    b = run_store.get(store, ids[1])
    assert b["deps"] == [ids[0]] and run_store.get(store, ids[2])["deps"] == [ids[0], ids[1]]


def test_add_plan_rejects_unknown_dep_key(store):
    brace_store.set_brace(store, "r1", "g")
    with pytest.raises(ValueError):
        run_store.add_plan(store, "r1", [{"key": "x", "title": "t", "deps": ["nope"]}])


def test_ready_set_is_dependency_gated(store):
    ids = _plan(store)
    ready = [it["id"] for it in run_store.ready_set(store, "r1")]
    assert ready == [ids[0]]                                   # only the dep-free item
    run_store.set_status(store, ids[0], "done")
    ready = [it["id"] for it in run_store.ready_set(store, "r1")]
    assert ready == [ids[1]]                                   # b unlocks; c still waits on b
    run_store.set_status(store, ids[1], "done")
    assert [it["id"] for it in run_store.ready_set(store, "r1")] == [ids[2]]


def test_progress_complete_only_when_all_terminal(store):
    ids = _plan(store)
    assert run_store.progress(store, "r1")["complete"] is False
    for i in ids:
        run_store.set_status(store, i, "done")
    assert run_store.progress(store, "r1")["complete"] is True


def test_state_persists_for_resume(store):
    ids = _plan(store)
    run_store.set_status(store, ids[0], "done", worktree_branch="wt-a")
    # a "fresh session" just re-reads the store
    assert run_store.get(store, ids[0])["status"] == "done"
    assert run_store.get(store, ids[0])["worktree_branch"] == "wt-a"


# --- driver policy: advance_item ------------------------------------------------------------------
def test_verified_item_is_done(store):
    ids = _plan(store)
    r = loop.advance_item(store, ids[0], cascade_result=_PASS[0], critic_verdict=_PASS[1], **_PROV)
    assert r["status"] == "done" and run_store.get(store, ids[0])["status"] == "done"


def test_unverified_item_retries_then_dies(store):
    ids = _plan(store)
    for _ in range(loop.DEFAULT_MAX_ATTEMPTS):
        run_store.record_attempt(store, ids[0])
        r = loop.advance_item(store, ids[0], cascade_result=_FAIL[0], critic_verdict=_FAIL[1])
    assert r["status"] == "dead"                               # gave up after max attempts


def test_unverified_under_max_attempts_retries(store):
    ids = _plan(store)
    run_store.record_attempt(store, ids[0])                    # attempt 1 of 3
    r = loop.advance_item(store, ids[0], cascade_result=_FAIL[0], critic_verdict=_FAIL[1])
    assert r["status"] == "pending"


def test_critic_absence_is_not_verified(store):
    ids = _plan(store)
    r = loop.advance_item(store, ids[0], cascade_result={"passed": True}, critic_verdict=None)
    assert r["status"] == "pending"                            # cascade pass alone ≠ verified


def test_checkpoint_escalate_overrides_a_green_build(store):
    ids = _plan(store)
    r = loop.advance_item(store, ids[0], cascade_result=_PASS[0], critic_verdict=_PASS[1],
                          checkpoint_decision={"decision": "escalate", "reason": "irreversible"})
    assert r["status"] == "escalated" and run_store.get(store, ids[0])["status"] == "escalated"


# --- driver policy: next_step (breakers FIRST) ----------------------------------------------------
def test_next_step_dispatches_ready_wave(store):
    _plan(store)
    s = loop.next_step(store, "r1", iteration=1)
    assert s["action"] == "dispatch" and len(s["ready"]) == 1


def test_next_step_halts_on_budget_before_dispatch(store):
    _plan(store)
    brace_store.set_brace(store, "r1", "g", thresholds={"halt_tokens_cap": 1000})
    checkpoint_ledger.bump(store, "r1", tokens=2000)
    s = loop.next_step(store, "r1", iteration=1)
    assert s["action"] == "halt" and "budget" in s["reason"]


def test_next_step_halts_on_thrash(store):
    _plan(store)
    atts = ["build the store thing"] * 3
    s = loop.next_step(store, "r1", iteration=4, recent_failed_attempts=atts)
    assert s["action"] == "halt" and "health" in s["reason"]


def test_next_step_done_when_all_terminal(store):
    ids = _plan(store)
    for i in ids:
        run_store.set_status(store, i, "done")
    assert loop.next_step(store, "r1", iteration=5)["action"] == "done"


def test_next_step_escalates_when_frontier_blocked(store):
    ids = _plan(store)
    run_store.set_status(store, ids[0], "escalated")           # a blocks b and c
    s = loop.next_step(store, "r1", iteration=2)
    assert s["action"] == "escalate" and len(s["blocked"]) == 2


# --- REGRESSION: cub-critic findings on the Phase-1 DAG + policy -------------------------------------
def test_terminal_states_are_sticky(store):
    # audit CRITICAL: a repeated advance_item must NOT flip an escalated (or done/dead) item
    ids = _plan(store)
    loop.advance_item(store, ids[0], cascade_result=_PASS[0], critic_verdict=_PASS[1],
                      checkpoint_decision={"decision": "escalate", "reason": "irreversible"})
    assert run_store.get(store, ids[0])["status"] == "escalated"
    r = loop.advance_item(store, ids[0], cascade_result=_PASS[0], critic_verdict=_PASS[1])   # bare re-verify
    assert r["status"] == "escalated" and "terminal" in r["reason"]
    assert run_store.get(store, ids[0])["status"] == "escalated"       # not flipped to done


def test_done_and_dead_are_also_sticky(store):
    ids = _plan(store)
    loop.advance_item(store, ids[0], cascade_result=_PASS[0], critic_verdict=_PASS[1], **_PROV)
    assert run_store.get(store, ids[0])["status"] == "done"
    loop.advance_item(store, ids[0], cascade_result=_FAIL[0], critic_verdict=_FAIL[1])       # can't un-done it
    assert run_store.get(store, ids[0])["status"] == "done"


def test_next_step_does_not_crash_on_non_string_attempts(store):
    _plan(store)
    s = loop.next_step(store, "r1", iteration=1, recent_failed_attempts=[{"weird": "dict"}, None, "x"])
    assert s["action"] in ("dispatch", "halt")                        # no AttributeError


def test_add_plan_rejects_duplicate_keys(store):
    brace_store.set_brace(store, "r1", "g")
    with pytest.raises(ValueError):
        run_store.add_plan(store, "r1", [{"key": "d", "title": "A"}, {"key": "d", "title": "B"}])
    assert run_store.items(store, "r1") == []                         # nothing persisted (fail-closed)


def test_add_plan_rejects_self_dependency_and_cycles(store):
    brace_store.set_brace(store, "r1", "g")
    with pytest.raises(ValueError):
        run_store.add_plan(store, "r1", [{"key": "a", "title": "A", "deps": ["a"]}])
    with pytest.raises(ValueError):
        run_store.add_plan(store, "r1", [{"key": "a", "title": "A", "deps": ["b"]},
                                         {"key": "b", "title": "B", "deps": ["a"]}])
    assert run_store.items(store, "r1") == []


def test_add_plan_rejects_whitespace_title(store):
    brace_store.set_brace(store, "r1", "g")
    with pytest.raises(ValueError):
        run_store.add_plan(store, "r1", [{"key": "a", "title": "   "}])


# --- Phase 3: batched completeness report ----------------------------------------------------------
def test_run_report_is_honest_about_incomplete_work(store):
    ids = _plan(store)
    run_store.set_status(store, ids[0], "done")
    run_store.set_status(store, ids[1], "escalated")
    rep = loop.run_report(store, "r1")
    assert rep["needs_human"] is True                              # something unresolved → never reads green
    assert len(rep["escalated"]) == 1 and len(rep["done"]) == 1
    assert len(rep["blocked"]) == 1                                # c is blocked behind escalated b
    assert rep["complete"] is False


def test_run_report_clean_when_all_done(store):
    ids = _plan(store)
    for i in ids:
        run_store.set_status(store, i, "done")
    rep = loop.run_report(store, "r1")
    assert rep["needs_human"] is False and rep["complete"] is True and len(rep["done"]) == 3


# --- REGRESSION: generator≠evaluator is now MECHANIZED, not prose (audit soft-spot) -----------------
def test_self_scored_evidence_never_reaches_done(store):
    ids = _plan(store)
    # perfect cascade+critic but builder == scorer → must NOT be done (fail-closed to retry)
    r = loop.advance_item(store, ids[0], cascade_result=_PASS[0], critic_verdict=_PASS[1],
                          built_by="agent-x", scored_by="agent-x")
    assert r["status"] == "pending" and run_store.get(store, ids[0])["status"] != "done"


def test_missing_provenance_never_reaches_done(store):
    ids = _plan(store)
    r = loop.advance_item(store, ids[0], cascade_result=_PASS[0], critic_verdict=_PASS[1])   # no built_by/scored_by
    assert r["status"] == "pending"
    r2 = loop.advance_item(store, ids[1], cascade_result=_PASS[0], critic_verdict=_PASS[1],
                           built_by="a", scored_by="")                                        # scorer unnamed
    assert r2["status"] == "pending"


def test_case_variant_provenance_is_not_independent(store):
    ids = _plan(store)
    r = loop.advance_item(store, ids[0], cascade_result=_PASS[0], critic_verdict=_PASS[1],
                          built_by="Agent-X", scored_by="agent-x")                            # same identity, cased
    assert r["status"] == "pending"


def test_independent_provenance_reaches_done(store):
    ids = _plan(store)
    r = loop.advance_item(store, ids[0], cascade_result=_PASS[0], critic_verdict=_PASS[1],
                          built_by="builder", scored_by="critic")
    assert r["status"] == "done"
