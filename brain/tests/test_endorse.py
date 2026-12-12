"""Endorsement reward — centroid math (injected vectors) + fail-open + the honest gold gate.

The suite runs with ollama DISABLED, so train()/predict() must degrade to dormant, and the model
math is tested directly on synthetic vectors (no embedding I/O)."""

import json

import numpy as np

from ambient.drive import endorse


def test_centroids_and_margin_separate():
    # endorsed points cluster near +x, rejected near -x
    vecs = np.array([[1.0, 0.1], [0.9, -0.1], [-1.0, 0.1], [-0.9, -0.2]])
    labels = np.array([1, 1, 0, 0])
    weights = np.array([1.0, 1.0, 1.0, 1.0])
    ec, rc = endorse._centroids(vecs, labels, weights)
    m = endorse._margins(vecs, np.asarray(ec), np.asarray(rc))
    assert m[0] > 0 and m[1] > 0            # endorsed side → positive margin
    assert m[2] < 0 and m[3] < 0            # rejected side → negative margin


def test_calibration_monotonic():
    m = np.array([-2.0, -1.0, 0.0, 1.0, 2.0])
    y = np.array([0.0, 0.0, 0.0, 1.0, 1.0])
    w = np.ones(5)
    a, b = endorse._fit1d(m, y, w)
    assert a > 0                            # higher margin → higher prob
    assert endorse._prob(2.0, (a, b)) > endorse._prob(-2.0, (a, b))


def test_fail_open_without_ollama(store):
    # ollama off in tests → train stores nothing, predict is None, model dormant
    res = endorse.train(store)
    assert res["stored"] is False and "ollama" in res["reason"]
    assert endorse.predict(store, "anything") is None
    assert endorse.is_promoted(store) is False


def _seed_model(store, **eval_fields):
    # defaults describe a model that clears every gate; tests override one field to fail one gate.
    ev = {"gold_n": endorse.MIN_GRADES, "gold_pos": endorse.MIN_POS,
          "gold_auc": 0.85, "gold_auc_lb": 0.70, "genre_auc": 0.55}
    ev.update(eval_fields)
    store.execute("INSERT INTO meta(key,value) VALUES ('endorse_model', ?)",
                  (json.dumps({"endorsed": [1.0, 0.0], "rejected": [-1.0, 0.0],
                               "calib": [1.0, 0.0], "eval": ev}),))
    store.commit()


def test_gate_requires_enough_gold(store):
    _seed_model(store, gold_n=5)                          # < MIN_GRADES even with strong AUC
    assert endorse.is_promoted(store) is False


def test_gate_requires_enough_positives(store):
    _seed_model(store, gold_pos=2)                        # < MIN_POS real accepts → too thin to trust
    assert endorse.is_promoted(store) is False


def test_gate_promotes_when_beats_chance_and_genre(store):
    _seed_model(store, gold_auc=0.83, gold_auc_lb=0.70, genre_auc=0.55)   # beats both
    assert endorse.is_promoted(store) is True


def test_gate_dormant_when_lower_bound_below_gate(store):
    _seed_model(store, gold_auc=0.72, gold_auc_lb=0.55)   # AUC LB 0.55 < 0.60 → not above chance
    assert endorse.is_promoted(store) is False


def test_gate_dormant_when_confounded_by_genre(store):
    # REGRESSION for the evaluator's finding: strong raw AUC but the GENRE baseline is just as strong
    # (source-separable gold) → the model hasn't shown content taste → dormant.
    _seed_model(store, gold_auc=0.83, gold_auc_lb=0.70, genre_auc=0.80)   # 0.83 < 0.80 + 0.10
    assert endorse.is_promoted(store) is False
