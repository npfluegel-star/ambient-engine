"""Pillar 3 — verifier agreement/escalation (honest replacement for the broken BTS honesty-flag): a split among
no-oracle verifiers ESCALATES to a stronger check and blames NO verifier (the minority may be the correct one)."""

from ambient.engine import peerpredict


def test_disagreement_escalates_and_blames_no_one():
    # THE killer case the old BTS got backwards: 3 verifiers pass a diff, 1 dissents. It must ESCALATE and must
    # NOT flag/penalize the lone dissenter (who could be the correct one) — no per-verifier blame exists at all.
    res = peerpredict.agreement(["pass", "pass", "pass", "fail"])
    assert res["escalate"] is True and res["agreement"] == 0.75 and res["majority"] == "pass"
    assert "flag" not in res and "flagged" not in res and "per_verifier" not in res   # no blame assigned


def test_unanimous_does_not_escalate():
    res = peerpredict.agreement(["pass", "pass", "pass"])
    assert res["unanimous"] is True and res["escalate"] is False and res["majority"] == "pass"


def test_single_verifier_escalates_cannot_corroborate():
    res = peerpredict.agreement(["pass"])
    assert res["escalate"] is True and res["n"] == 1


def test_split_threshold_can_demand_stronger_agreement():
    # require >2/3 agreement: 2-of-3 (0.667) is below → escalate even without a full split
    res = peerpredict.agreement(["pass", "pass", "fail"], split_threshold=0.7)
    assert res["escalate"] is True and res["agreement"] == round(2 / 3, 3)
