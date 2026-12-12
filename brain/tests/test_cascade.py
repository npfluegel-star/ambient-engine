"""Phase A2 — verification cascade + risk-proportional depth. Cheap stages prune first (a failing candidate never
reaches the expensive adversarial tier); reversible+small+familiar earns the fast lane, everything else full."""

from ambient.engine import cascade
from ambient.store import action_trust


def test_cascade_prunes_at_the_cheapest_failing_stage(store):
    calls = []

    def stage(name, ok):
        def _f():
            calls.append(name)
            return {"passed": ok}
        return _f

    r = cascade.run([("static", stage("static", False)), ("tests", stage("tests", True)),
                     ("adversarial", stage("adversarial", True))])
    assert r["passed"] is False and r["failed_at"] == "static" and r["tiers_run"] == 1
    assert calls == ["static"]                               # the expensive tiers NEVER ran (pruned)


def test_cascade_passes_when_all_run_stages_pass(store):
    r = cascade.run([("static", lambda: {"passed": True}), ("tests", lambda: {"passed": True})], up_to=1)
    assert r["passed"] is True and r["tiers_run"] == 2


def test_up_to_caps_the_depth(store):
    ran = []
    stages = [("static", lambda: ran.append("s") or {"passed": True}),
              ("tests", lambda: ran.append("t") or {"passed": True}),
              ("adversarial", lambda: ran.append("a") or {"passed": True})]
    cascade.run(stages, up_to=1)
    assert "a" not in ran                                    # the adversarial tier was capped out


def test_a_crashing_stage_is_a_failure_not_a_skip(store):
    def boom():
        raise RuntimeError("stage exploded")
    r = cascade.run([("static", boom), ("tests", lambda: {"passed": True})])
    assert r["passed"] is False and r["failed_at"] == "static"   # fail-closed


def test_reversible_small_familiar_gets_the_fast_lane(store):
    for _ in range(25):
        action_trust.record_outcome(store, "edit_module", "approved", confidence=0.9)
    store.commit()
    d = cascade.depth_for(store, "edit_module", files_touched=1, novel=False)
    assert d["up_to"] == 1 and d["lane"] == "fast"          # skip the adversarial tier


def test_irreversible_gets_full_gauntlet(store):
    for cls in ("send_email", "wire_transfer", "deploy_release"):
        d = cascade.depth_for(store, cls, files_touched=1)
        assert d["up_to"] == 2 and d["lane"] == "full", cls


def test_verb_missed_outward_action_does_not_get_the_fast_lane(store):
    # REGRESSION (evaluator 0.97): 'close_position'/'export_customer_data' read 'reversible' (fail-open) → got the
    # fast lane (skipped adversarial). The positive is_clearly_internal gate keeps them on the full gauntlet.
    for cls in ("close_position", "export_customer_data", "archive_and_purge", "close_file"):
        d = cascade.depth_for(store, cls, files_touched=1)
        assert d["up_to"] == 2 and d["lane"] == "full", cls   # unrecognised verb → default-deny → full


def test_large_or_novel_reversible_still_full(store):
    assert cascade.depth_for(store, "edit_module", files_touched=10)["up_to"] == 2   # big diff
    assert cascade.depth_for(store, "edit_module", files_touched=1, novel=True)["up_to"] == 2   # novel
