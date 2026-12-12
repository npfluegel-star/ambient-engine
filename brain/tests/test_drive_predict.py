"""Offline proof (Next-Drive) — group-split (no leakage), balanced accuracy, kNN beats floor, gate."""

import json
import random

from ambient.drive import predict
from ambient.engine import semantic
from ambient.store import episodes


def test_group_split_is_deterministic_and_stable():
    # same session_id always lands on the same side — no decision point can straddle the boundary
    for sid in ("s1", "s2", "abc", "xyz", ""):
        assert predict._is_test_session(sid) == predict._is_test_session(sid)
    # and it actually splits both ways across many sessions
    sides = {predict._is_test_session(f"s{i}") for i in range(50)}
    assert sides == {True, False}


def test_balanced_accuracy_handles_imbalance():
    # 8 of class A (all right), 2 of class B (all wrong) → raw 0.8 but balanced (1.0+0.0)/2 = 0.5
    pairs = [("A", "A")] * 8 + [("B", "A")] * 2
    assert predict._balanced_accuracy(pairs, ["A", "B"]) == 0.5
    assert predict._raw_accuracy(pairs) == 0.8


def test_eval_knn_beats_floor_on_separable(store, monkeypatch):
    rng = random.Random(0)
    vecs = {}
    for si in range(20):
        for j in range(3):
            cls = "correct" if (si + j) % 2 == 0 else "commit"
            eid = episodes.record(store, {
                "session_id": f"s{si}", "ts": f"t{j}", "situation": f"sit {si}-{j}",
                "prior_action": "x", "user_action": f"prompt {si}-{j}", "action_class": cls,
                "source": "qwen"})
            base = [1.0, 0.0] if cls == "correct" else [0.0, 1.0]
            vecs[eid] = [base[0] + rng.uniform(-0.1, 0.1), base[1] + rng.uniform(-0.1, 0.1)]
    store.commit()
    monkeypatch.setattr(semantic, "episode_vecs", lambda conn: vecs)   # synthetic embeddings
    res = predict.eval_knn(store, k=3, min_eps=10, min_train=5, min_test_split=3)
    assert res["ran"] is True
    # situation-vec cleanly separates class → retrieval-vote crushes the majority floor
    assert res["knn_balanced_acc"] > res["majority_balanced_acc"] + 0.2
    assert res["knn_balanced_acc"] > 0.8


def test_eval_knn_fail_open_without_embeddings(store, monkeypatch):
    monkeypatch.setattr(semantic, "episode_vecs", lambda conn: {})
    assert predict.eval_knn(store)["ran"] is False


def _seed_eval(store, **fields):
    ev = {"ran": True, "n_test": predict.MIN_TEST, "knn_balanced_acc": 0.40,
          "majority_balanced_acc": 0.10}
    ev.update(fields)
    store.execute("INSERT INTO meta(key,value) VALUES ('drive_predict_eval', ?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(ev),))
    store.commit()


def test_gate_promotes_when_knn_beats_floor(store):
    _seed_eval(store, knn_balanced_acc=0.40, majority_balanced_acc=0.10)  # +0.30 >= margin
    assert predict.is_promoted(store) is True


def test_gate_dormant_on_thin_test_or_small_lift(store):
    _seed_eval(store, n_test=50)                     # < MIN_TEST
    assert predict.is_promoted(store) is False
    _seed_eval(store, knn_balanced_acc=0.15, majority_balanced_acc=0.10)  # +0.05 < margin
    assert predict.is_promoted(store) is False
