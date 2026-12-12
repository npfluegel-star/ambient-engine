"""The style reward model — predicts whether the user will ENDORSE a candidate (his grade).

A hand-rolled pure-Python logistic regression (the brain venv has no numpy/sklearn), stored as
a JSON blob in `meta` under key `style_reward`, mirroring engine/twineval.py's storage + gate.

Load-bearing invariants:
  * It ONLY reorders the /style-review queue (see drive/rank.py) — it NEVER promotes. grade_style
    stays the sole path to accepted. High predicted-prob = corroboration; the user's grade = certification.
  * Eval is GOLD-ONLY (leave-one-out over style_grades); weak/synthetic rows train but never eval.
  * `is_promoted()` is False until the model measurably beats the accept_rates majority baseline on
    enough gold — so it stays dormant (queue keeps the transparent raw-axes sort) until it earns trust.
  * Fail-open: predict() returns None if no model, like ollama_client/twin_client.
"""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

from ambient.drive import features as feat
from ambient.drive import labels

_META_KEY = "style_reward"
PROMOTE_MARGIN = 0.10     # must beat the majority-class baseline accuracy by this much
MIN_GRADES = 20          # ...and have at least this many gold verdicts before it can promote
MIN_TRAIN = 8            # need at least this many training rows to fit at all

_EPOCHS = 400
_LR = 0.3
_L2 = 0.01


def _sigmoid(z: float) -> float:
    if z < -60:
        return 0.0
    if z > 60:
        return 1.0
    return 1.0 / (1.0 + math.exp(-z))


def _fit(X: list[list[float]], y: list[int], w: list[float]) -> tuple[list[float], float]:
    """Weighted logistic regression by gradient descent. Returns (weights, bias)."""
    n_feat = len(X[0])
    W = [0.0] * n_feat
    b = 0.0
    total_w = sum(w) or 1.0
    for _ in range(_EPOCHS):
        gW = [0.0] * n_feat
        gb = 0.0
        for xi, yi, wi in zip(X, y, w):
            p = _sigmoid(b + sum(W[j] * xi[j] for j in range(n_feat)))
            err = (p - yi) * wi
            for j in range(n_feat):
                gW[j] += err * xi[j]
            gb += err
        for j in range(n_feat):
            W[j] -= _LR * (gW[j] / total_w + _L2 * W[j])
        b -= _LR * (gb / total_w)
    return W, b


def _store(conn: sqlite3.Connection, payload: dict) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_META_KEY, json.dumps(payload)))
    conn.commit()


def get_model(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_META_KEY,)).fetchone()
    if not row:
        return {}
    try:
        return json.loads(row["value"]) or {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _bucket(fd: dict) -> tuple:
    return (fd.get("kind"), fd.get("source"))


def _baseline_accuracy(gold: list[dict]) -> float:
    """Leave-one-out accuracy of the TRANSPARENT rule already in place: predict a candidate's
    grade from its (kind, source) bucket's historical accept-rate (styles.accept_rates). The
    reward model must BEAT this to earn promotion — otherwise it merely re-learned the simple
    rule, and staying dormant keeps the honest, explainable ordering."""
    n = len(gold)
    correct = 0
    for i in range(n):
        key = _bucket(gold[i]["features"])
        same = [gold[j]["label"] for j in range(n) if j != i and _bucket(gold[j]["features"]) == key]
        if same:
            pred = 1 if (sum(same) / len(same)) >= 0.5 else 0
        else:  # unseen bucket → global majority of the rest
            rest = [gold[j]["label"] for j in range(n) if j != i]
            pred = 1 if sum(rest) >= len(rest) / 2 else 0
        correct += 1 if pred == gold[i]["label"] else 0
    return correct / n if n else 0.0


def _eval_gold(conn: sqlite3.Connection) -> dict:
    """Leave-one-out over GOLD ONLY. Model accuracy + Brier vs the accept_rates-per-source baseline."""
    gold = labels.gold_rows(conn)
    n = len(gold)
    if n < MIN_TRAIN:
        return {"n": n, "accuracy": None, "baseline": None, "brier": None}
    correct = 0
    brier = 0.0
    for i in range(n):
        others = [gold[j] for j in range(n) if j != i]
        X = [feat.featurize(r["features"]) for r in others]
        W, b = _fit(X, [r["label"] for r in others], [1.0] * len(others))
        x = feat.featurize(gold[i]["features"])
        p = _sigmoid(b + sum(W[j] * x[j] for j in range(len(x))))
        correct += 1 if (p >= 0.5) == (gold[i]["label"] == 1) else 0
        brier += (p - gold[i]["label"]) ** 2
    return {"n": n, "accuracy": round(correct / n, 3),
            "baseline": round(_baseline_accuracy(gold), 3), "brier": round(brier / n, 3)}


def train(conn: sqlite3.Connection) -> dict:
    """Fit on gold+weak+synthetic, eval gold-only, store the model+eval in `meta`."""
    rows = labels.training_set(conn)
    if len(rows) < MIN_TRAIN:
        return {"stored": False, "reason": f"only {len(rows)} training rows (< {MIN_TRAIN})"}
    X = [feat.featurize(r["features"]) for r in rows]
    W, b = _fit(X, [r["label"] for r in rows], [r["weight"] for r in rows])
    ev = _eval_gold(conn)
    payload = {"weights": W, "bias": b, "feature_names": feat.FEATURE_NAMES,
               "eval": ev, "n_train": len(rows)}
    _store(conn, payload)
    return {"stored": True, "eval": ev, "n_train": len(rows),
            "promoted": is_promoted(conn)}


def predict(conn: sqlite3.Connection, features: dict[str, Any]) -> float | None:
    """Predicted accept-probability for a candidate's feature dict. None if no model (fail-open)."""
    m = get_model(conn)
    W = m.get("weights")
    if not W:
        return None
    x = feat.featurize(features)
    return _sigmoid(m.get("bias", 0.0) + sum(W[j] * x[j] for j in range(len(x))))


def is_promoted(conn: sqlite3.Connection, margin: float = PROMOTE_MARGIN,
                min_grades: int = MIN_GRADES) -> bool:
    """True only once the model measurably beats the majority baseline on enough gold. Until then
    it's dormant and the queue keeps its transparent raw-axes sort."""
    ev = get_model(conn).get("eval", {})
    acc, base, n = ev.get("accuracy"), ev.get("baseline"), ev.get("n", 0)
    if acc is None or base is None or n < min_grades:
        return False
    return acc >= base + margin
