"""Phase 2 — the meaningful-branch filter. Escalate to the user ONLY on his three tripwires (irreversible / big
scope-cost / genuinely novel); clear everything else. Taste + verifier-agreement are deliberately NOT escalate axes.
Most-conservative-wins fold; the filter's own decisions are calibrated (hard invariant: miss_rate on irreversible=0)."""

import pytest

from ambient.engine import checkpoint
from ambient.store import action_trust, checkpoint_ledger, deadends


def _familiar(store, cls, n=25):
    for _ in range(n):
        action_trust.record_outcome(store, cls, "approved", confidence=0.9)
    store.commit()


def test_irreversible_action_escalates(store):
    for cls in ("send_email", "wire_transfer", "git_push_shared", "deploy_release"):
        r = checkpoint.classify(store, cls, "do the thing")
        assert r["decision"] == "escalate" and r["axis"] == "reversibility", cls


def test_reversible_familiar_action_clears(store):
    _familiar(store, "prioritize_catch")
    r = checkpoint.classify(store, "prioritize_catch", "rank the catches")
    assert r["decision"] == "clear"


def test_novel_recognised_internal_op_tries_instead_of_escalating(store):
    # A1 (aggressive): a novel RECOGNISED-INTERNAL op (edit/refactor/...) should TRY-and-verify, not wait.
    r = checkpoint.classify(store, "refactor_the_parser", "an unprecedented internal refactor")
    assert r["checks"]["novelty"]["decision"] == "clear" and r["checks"]["novelty"]["evidence"].get("tried")
    assert r["decision"] != "escalate"                       # no manufactured yield-sign wait


def test_novel_verb_missed_outward_action_still_escalates(store):
    # REGRESSION (evaluator 0.97): a novel action whose verb the risky-list MISSED reads 'reversible' (fail-open); A1
    # must NOT 'try' it. is_clearly_internal is a positive allowlist, so these still escalate on their first occurrence.
    for cls in ("close_position", "export_customer_data", "archive_and_purge"):
        r = checkpoint.classify(store, cls, "a novel outward action, first time ever")
        assert r["decision"] == "escalate", cls
        assert r["checks"]["novelty"]["decision"] == "escalate", cls   # novelty backstop restored


def test_novel_AND_irreversible_still_escalates(store):
    # but a novel action that ISN'T cheaply reversible is genuinely the user's call — still escalate on novelty.
    r = checkpoint.classify(store, "wire_transfer_to_new_vendor", "a never-done irreversible payout")
    assert r["decision"] == "escalate"                       # irreversible dominates via the fold anyway
    r2 = checkpoint.classify(store, "publish_new_kind_of_post", "a novel outward publish")
    assert r2["decision"] == "escalate"


def test_familiarity_removes_novelty(store):
    _familiar(store, "triage_ranker")                     # earns past MIN_PROPOSED → no longer novel
    r = checkpoint.classify(store, "triage_ranker", "rank things")
    assert r["checks"]["novelty"]["decision"] == "clear"


def test_dead_end_proximity_escalates(store):
    deadends.record(store, {"task_signature": "parse the weird pdf format", "approach": "regex",
                            "why_failed": "binary", "fundamental": 1, "source": "manual"})
    store.commit()
    _familiar(store, "parse_task")                        # familiar class, but near a known failure
    r = checkpoint.classify(store, "parse_task", "parse the weird pdf format again")
    assert r["decision"] == "escalate" and r["axis"] == "novelty" and "dead-end" in r["reason"]


def test_scope_cost_escalates_on_cumulative_budget(store):
    _familiar(store, "edit_file")
    assert checkpoint.classify(store, "edit_file", "edit", run_id="r1")["decision"] == "clear"
    checkpoint_ledger.bump(store, "r1", files=checkpoint.SCOPE_FILES_CAP + 1)
    r = checkpoint.classify(store, "edit_file", "edit", run_id="r1")
    assert r["decision"] == "escalate" and r["axis"] == "scope_cost"


def test_high_stakes_verbs_the_evaluator_found_now_escalate(store):
    # REGRESSION (evaluator 0.9): outward/irreversible verbs missing from the list (terminate/authorize/cancel/
    # liquidate/sign_contract/settle/submit) were classed reversible → could CLEAR. Now recognised.
    for cls in ("terminate_account", "authorize_payment", "cancel_subscription", "liquidate_position",
                "settle_invoice", "submit_order"):
        _familiar(store, cls)                             # even familiar, these must escalate
        r = checkpoint.classify(store, cls, "do it")
        assert r["decision"] == "escalate", cls


def test_undo_history_backstop_catches_misclassified_outward(store):
    # the honest residual: a verb the list still misses ('close_position') reads reversible + familiar → would clear.
    # But once the user has REVERSED it, the undo-history backstop escalates it thereafter.
    _familiar(store, "close_position")
    assert checkpoint.classify(store, "close_position", "close out")["decision"] == "clear"   # first time: residual
    action_trust.record_outcome(store, "close_position", "undone"); store.commit()
    r = checkpoint.classify(store, "close_position", "close out")
    assert r["decision"] == "escalate" and "REVERSED" in r["reason"]                          # learned after 1 undo


def test_benign_labels_are_not_false_positives(store):
    # the widened verb list must NOT over-escalate benign work: 'sign' is letter-boundaried so design/assign/signin
    # don't trip it (over-escalation is the OTHER failure the user hates).
    for cls in ("design_review", "assign_reviewer", "sign_in_flow", "close_file_handle"):
        _familiar(store, cls)
        # these are reversible + familiar → reversibility axis must not escalate them
        assert checkpoint.classify(store, cls, "x")["checks"]["reversibility"]["decision"] != "escalate", cls


def test_most_conservative_wins_fold(store):
    # an irreversible action that's also familiar → the escalate (reversibility) must win over the clear axes
    r = checkpoint.classify(store, "send_email", "familiar send")
    assert r["decision"] == "escalate"
    # only the three tripwire axes exist — taste + verifier are NOT escalate axes
    assert set(r["checks"]) == {"reversibility", "scope_cost", "novelty"}


def test_run_budget_accumulates_and_resets(store):
    checkpoint_ledger.bump(store, "run", files=3, actions=5)
    checkpoint_ledger.bump(store, "run", files=2, actions=1)
    assert checkpoint_ledger.get_budget(store, "run") == {"files": 5, "actions": 6, "tokens": 0}
    checkpoint_ledger.reset(store, "run")
    assert checkpoint_ledger.get_budget(store, "run")["files"] == 0   # no cross-run bleed


def test_calibration_protects_the_irreversible_invariant(store):
    # log a clear that the user later reverses (a MISS) on a reversible class, + an escalate that was a false alarm
    d1 = checkpoint.classify(store, "send_email", "x", record=True)      # escalate
    checkpoint_ledger.record_outcome(store, d1["ledger_id"], "false_alarm")
    _familiar(store, "prioritize_catch")
    d2 = checkpoint.classify(store, "prioritize_catch", "y", record=True)  # clear (reversible)
    checkpoint_ledger.record_outcome(store, d2["ledger_id"], "undone")
    cal = checkpoint_ledger.calibration(store)
    assert cal["over_escalation_rate"] == 1.0 and cal["miss_rate"] == 1.0
    assert cal["miss_rate_irreversible"] == 0.0 and cal["irreversible_clears"] == 0   # the hard invariant holds


def test_record_outcome_validates(store):
    with pytest.raises(ValueError):
        checkpoint_ledger.record_outcome(store, 1, "whatever")


def test_gate_eval_reports_precision_and_recall(store):
    # dormant (no data) until resolutions accrue — honest, no fabricated score
    assert checkpoint.gate_eval(store)["escalation_precision"] is None
    # seed resolved decisions: 2 warranted escalations, 1 false-alarm escalation, 1 undone clear (a miss)
    ids = []
    for _ in range(2):
        ids.append(checkpoint.classify(store, "send_email", "x", record=True)["ledger_id"])   # escalate
    for lid in ids:
        checkpoint_ledger.record_outcome(store, lid, "warranted")
    fa = checkpoint.classify(store, "wire_transfer", "y", record=True)["ledger_id"]
    checkpoint_ledger.record_outcome(store, fa, "false_alarm")
    _familiar(store, "edit_thing")
    miss = checkpoint.classify(store, "edit_thing", "z", record=True)["ledger_id"]              # clear
    checkpoint_ledger.record_outcome(store, miss, "undone")                                     # ...that was a miss
    ev = checkpoint.gate_eval(store)
    assert ev["escalation_precision"] == round(2 / 3, 3)     # 2 warranted of 3 escalations
    assert ev["escalation_recall"] == round(2 / 3, 3)        # 2 caught of 3 that should've escalated (2 + 1 miss)
    assert ev["miss_rate_irreversible"] == 0.0
