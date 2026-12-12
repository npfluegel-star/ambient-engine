"""The style reward model — pure-Python LR, gold-only eval, dormant-until-earned gate.

Locks the load-bearing invariants: eval is gold-only, the model stays dormant on thin gold,
it only reorders (never promotes), and predict fails open.
"""

from ambient.drive import labels, rank, reward
from ambient.store import styles


def _cand(sig, source="detector", cons=0.9, kind="style"):
    return {"signature": sig, "kind": kind, "source": source,
            "frequency": 10, "applicable_n": 12, "consistency": cons, "effectiveness": None,
            "evidence": {"metrics": {"rung": 4}, "note": "n"}, "provenance": []}


def _grade(store, sig, verdict, **kw):
    sid = styles.insert(store, _cand(sig, **kw))
    styles.grade(store, sid, verdict)
    return sid


def test_regrade_uses_latest_verdict_only(store):
    # style_grades is append-only, but the gold set + accept_rates must use the LATEST verdict
    # per candidate — else a correction (accept→reject) leaves a self-contradictory pair.
    sid = _grade(store, "style:x", "accept")
    styles.grade(store, sid, "reject")  # the correction
    store.commit()
    gold = labels.gold_rows(store)
    assert len(gold) == 1 and gold[0]["label"] == 0        # latest = reject, not two rows
    assert styles.accept_rates(store)["n"] == 1            # not double-counted


def test_predict_fail_open_without_model(store):
    assert reward.predict(store, {"source": "detector", "consistency": 0.9}) is None
    assert reward.is_promoted(store) is False


def test_eval_set_is_gold_only(store):
    _grade(store, "style:a", "accept")
    _grade(store, "proc:b", "reject", source="usual_behavior", cons=0.3, kind="procedure")
    store.commit()
    # training set carries weak/synthetic; the eval set is strictly gold
    ts = labels.training_set(store)
    assert any(r["provenance"] == "synthetic" for r in ts)
    assert all(r["provenance"] == "gold" for r in labels.eval_set(store))


def test_reward_promotes_only_when_it_beats_the_simple_rule(store):
    # WITHIN one bucket (all detector/style), consistency separates accept from reject — signal
    # the per-source accept_rates baseline (bucket rate ~0.5) can't use but the model can.
    for i in range(12):
        _grade(store, f"style:acc{i}", "accept", source="detector", cons=0.95)
    for i in range(12):
        _grade(store, f"style:rej{i}", "reject", source="detector", cons=0.35)
    store.commit()
    res = reward.train(store)
    assert res["stored"]
    assert res["eval"]["baseline"] < 0.7          # the simple per-source rule is near chance here
    assert res["eval"]["accuracy"] >= res["eval"]["baseline"] + reward.PROMOTE_MARGIN
    assert reward.is_promoted(store)
    hi = reward.predict(store, {"source": "detector", "consistency": 0.95, "kind": "style"})
    lo = reward.predict(store, {"source": "detector", "consistency": 0.35, "kind": "style"})
    assert hi > 0.5 > lo


def test_source_separable_gold_does_NOT_promote(store):
    # The honest guardrail: if the transparent accept_rates rule already nails the data
    # (source perfectly separates), the model ties it and must stay DORMANT — no overclaim.
    for i in range(12):
        _grade(store, f"style:acc{i}", "accept", source="detector", cons=0.95)
    for i in range(12):
        _grade(store, f"proc:rej{i}", "reject", source="usual_behavior", cons=0.3, kind="procedure")
    store.commit()
    reward.train(store)
    assert reward.get_model(store)["eval"]["baseline"] >= 0.98  # simple rule already perfect
    assert reward.is_promoted(store) is False


def test_is_promoted_false_on_thin_gold(store):
    for i in range(4):  # < MIN_GRADES
        _grade(store, f"style:x{i}", "accept")
    store.commit()
    reward.train(store)
    assert reward.is_promoted(store) is False


def test_rank_dormant_uses_raw_axes(store):
    rows = [dict(_cand("style:a", cons=0.5), style_id="a", frequency=20, created_at="t"),
            dict(_cand("style:b", cons=0.9), style_id="b", frequency=4, created_at="t")]
    ordered = [r["signature"] for r in rank.rank(store, rows)]  # no model → dormant → raw-axes
    assert ordered == ["style:b", "style:a"]  # consistency desc


def test_rank_promoted_uses_prediction(store):
    # within-bucket consistency split → model promotes (beats the simple rule)
    for i in range(12):
        _grade(store, f"style:acc{i}", "accept", source="detector", cons=0.95)
    for i in range(12):
        _grade(store, f"style:rej{i}", "reject", source="detector", cons=0.35)
    store.commit()
    reward.train(store)
    assert reward.is_promoted(store)
    # the model learned high-consistency → accept; it should order by predicted-prob, so the
    # high-consistency candidate ranks first even against a lower-consistency one.
    rows = [dict(_cand("style:lo", source="detector", cons=0.4), style_id="lo", created_at="t"),
            dict(_cand("style:hi", source="detector", cons=0.95), style_id="hi", created_at="t")]
    ordered = [r["signature"] for r in rank.rank(store, rows)]
    assert ordered[0] == "style:hi"
