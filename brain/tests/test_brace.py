"""Phase 3 — the brace (front-loaded run spec) + stabilizer. The brace is the rigid core: its thresholds override the
checkpoint defaults, and the stabilizer flags when a run drifts from the braced goal/invariants (a meaningful branch)."""

from ambient.engine import checkpoint, stabilize
from ambient.store import action_trust, brace, checkpoint_ledger


def _familiar(store, cls, n=25):
    for _ in range(n):
        action_trust.record_outcome(store, cls, "approved", confidence=0.9)
    store.commit()


def test_set_and_get_brace(store):
    b = brace.set_brace(store, "run1", "build a rate limiter",
                        invariants=["never touch auth"], thresholds={"scope_files_cap": 3}, scout_budget=6)
    assert b["goal"] == "build a rate limiter" and b["invariants"] == ["never touch auth"]
    assert b["scout_budget"] == 6 and brace.get(store, "run1")["thresholds"]["scope_files_cap"] == 3


def test_brace_thresholds_override_checkpoint_defaults(store):
    _familiar(store, "edit_file")
    brace.set_brace(store, "run1", "small surgical fix", thresholds={"scope_files_cap": 2})
    checkpoint_ledger.bump(store, "run1", files=3)                 # 3 > the braced cap of 2 (but < the default 15)
    r = checkpoint.classify(store, "edit_file", "edit", run_id="run1")
    assert r["decision"] == "escalate" and r["axis"] == "scope_cost"   # the front-loaded tighter cap fires


def test_garbage_thresholds_never_crash_or_disable_the_filter(store):
    # REGRESSION (evaluator 0.93): a malformed threshold ("3"/None/non-dict) crashed classify() mid-build, returning
    # NOTHING → the whole filter (incl. the irreversible gate) silently disabled for the run. Must fail-SAFE now.
    _familiar(store, "edit_module")
    for bad in ({"scope_files_cap": "3"}, {"scope_files_cap": None}, {"scope_files_cap": [1, 2]},
                {"scope_files_cap": -5}, {"scope_files_cap": float("nan")}):
        brace.set_brace(store, "runx", "goal", thresholds=bad)
        # (a) does not crash, returns a real decision
        r = checkpoint.classify(store, "edit_module", "edit", run_id="runx")
        assert r["decision"] in ("clear", "reframe", "escalate")
        # (b) the irreversible crown-jewel STILL escalates despite the garbage brace
        assert checkpoint.classify(store, "deploy_release", "ship", run_id="runx")["decision"] == "escalate"


def test_a_broken_axis_fails_closed_to_escalate(store):
    # the fail-closed backstop: if any axis raises, the decision must be ESCALATE (pull the user in), never a silent clear.
    import ambient.engine.checkpoint as ck
    orig = ck._novelty_axis
    ck._novelty_axis = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        r = ck.classify(store, "edit_module", "edit")
        assert r["decision"] == "escalate" and "failing closed" in r["checks"]["novelty"]["reason"]
    finally:
        ck._novelty_axis = orig


def test_no_brace_uses_defaults(store):
    _familiar(store, "edit_file")
    checkpoint_ledger.bump(store, "run2", files=3)                 # under the default cap, no brace
    assert checkpoint.classify(store, "edit_file", "edit", run_id="run2")["decision"] == "clear"


def test_stabilizer_flags_a_violated_invariant(store):
    brace.set_brace(store, "run1", "build a rate limiter", invariants=["never touch auth"])
    r = stabilize.check(store, "run1", "editing the rate limiter core",
                        violated_invariants=["never touch auth"])
    assert r["drifted"] is True and r["escalate"] is True and "invariant" in r["reason"]


def test_stabilizer_soft_drift_on_zero_overlap(store):
    brace.set_brace(store, "run1", "build a rate limiter for the api")
    r = stabilize.check(store, "run1", "refactoring the css theme colors and fonts")
    assert r["drifted"] is True and r["escalate"] is True


def test_stabilizer_on_brace_is_clean(store):
    brace.set_brace(store, "run1", "build a rate limiter for the api")
    r = stabilize.check(store, "run1", "adding the rate limiter token bucket to the api")
    assert r["drifted"] is False


def test_stabilizer_no_brace_is_safe(store):
    assert stabilize.check(store, "unknown_run", "anything")["drifted"] is False
