"""Endorsement reward (F1 keystone) — learn 'what the user approves' from REVEALED behavior.

drive/reward.py predicts the user's endorsement but is dormant on ~4 hand-grades. This model amplifies it
using drive/revealed.py's behavioral corpus (thousands of implicit accept/reject signals) — the
drive/outcome.py escape (telemetry instead of gold), aimed at ENDORSEMENT instead of landing.

Approaches of every kind — prompts, judgment steers, style principles — are unified by their nomic
EMBEDDING, so the big auto-labeled revealed corpus and the tiny real-grade gold set share one space.
The model is a PROTOTYPE/CENTROID in that space (near-zero free params, so the tiny gold eval is
honest, not overfit):
    score(v) = cos(v, endorsed_centroid) - cos(v, rejected_centroid)
squashed to a probability by a 1-D logistic calibration fit on the revealed margins.

Honest gate (the anti-Claude test): on the HELD-OUT real `style_grades`, promote ONLY when the model
BOTH (a) ranks above chance by a margin (bootstrap AUC lower bound) AND (b) beats the transparent GENRE
baseline — the (kind, source) accept-rate rule — by a margin. (b) is load-bearing: an adversarial
review showed the raw held-out AUC (0.83) was a genre confound — the gold set's accepts (detector-
sourced) and rejects (mostly one blanket-disabled `usual_behavior` source) are near-perfectly source-
separable, so a model that merely reads the template scores high without learning taste. The gate
requires beating that. On today's source-confounded gold the model is correctly DORMANT — the honest
outcome until the user grades same-genre candidates (accepts AND rejects within one source). The centroids
never see a gold row (pure held-out); the embedded gold text is the PRINCIPLE only, never the signature
(its category marker leaks the genre). Non-autonomous; fail-open (needs ollama).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import numpy as np

from ambient.drive import labels as _labels
from ambient.drive import reward as _reward
from ambient.drive import revealed as _revealed
from ambient.engine import semantic
from ambient.store import styles as _styles

_META_KEY = "endorse_model"
MIN_GRADES = _reward.MIN_GRADES     # 20 — same honest bar as the style reward
PROMOTE_MARGIN = _reward.PROMOTE_MARGIN
PROMOTE_AUC = 0.5 + PROMOTE_MARGIN  # 0.60 — held-out gold RANKING must beat chance by the margin
MIN_POS = 5                        # ...and rest on at least this many real ACCEPTS (guards thin gold)
MIN_TRAIN = 40                      # need a real revealed corpus (both classes) to fit centroids
MAX_ROWS = 4000                    # cap embeddings per train (batch job); revealed corpus sample
_BOOT = 2000                       # bootstrap resamples for the gold-AUC lower bound


# --- pure vector math (testable without ollama; vectors injected) -----------

def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n else v


def _centroids(vecs: np.ndarray, labels: np.ndarray, weights: np.ndarray) -> tuple[list, list]:
    """Weighted, L2-normalized endorsed/rejected centroids. Returns (endorsed, rejected) as lists."""
    def _c(mask: np.ndarray) -> np.ndarray:
        w = weights[mask]
        if not len(w) or float(w.sum()) == 0.0:
            return np.zeros(vecs.shape[1])
        return _unit((vecs[mask] * w[:, None]).sum(axis=0) / w.sum())
    return _c(labels == 1).tolist(), _c(labels == 0).tolist()


def _margins(vecs: np.ndarray, endorsed: np.ndarray, rejected: np.ndarray) -> np.ndarray:
    """cos(v, endorsed) - cos(v, rejected) for L2-normalized centroids (rows need not be unit)."""
    vu = vecs / (np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9)
    return vu @ endorsed - vu @ rejected


def _fit1d(m: np.ndarray, y: np.ndarray, w: np.ndarray, epochs: int = 300, lr: float = 0.5
           ) -> tuple[float, float]:
    """1-D weighted logistic calibration p = sigmoid(a*m + b). Returns (a, b)."""
    a, b = 1.0, 0.0
    tw = float(w.sum()) or 1.0
    for _ in range(epochs):
        p = 1.0 / (1.0 + np.exp(-(a * m + b)))
        err = (p - y) * w
        a -= lr * float((err * m).sum()) / tw
        b -= lr * float(err.sum()) / tw
    return a, b


def _prob(margin: float, calib: tuple[float, float]) -> float:
    a, b = calib
    z = a * margin + b
    return float(1.0 / (1.0 + np.exp(-max(-60.0, min(60.0, z)))))


# --- corpus embedding -------------------------------------------------------

def _embed_rows(rows: list[dict]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Embed each row's text; drop rows that fail. Returns (vecs, labels, weights)."""
    vecs, labels, weights = [], [], []
    for r in rows[:MAX_ROWS]:
        v = semantic.embed(r["text"])
        if v is None:
            continue
        vecs.append(v)
        labels.append(int(r["label"]))
        weights.append(float(r["weight"]))
    if not vecs:
        return np.zeros((0, semantic.EMBED_DIM)), np.zeros(0), np.zeros(0)
    return np.asarray(vecs, float), np.asarray(labels, int), np.asarray(weights, float)


def _gold_eval_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Real grades as a HELD-OUT set: each graded style's principle text + its feature dict + verdict
    (latest verdict per style, mirroring labels.gold_rows). Text embeds into the shared space."""
    _styles.ensure(conn)
    rows = conn.execute(
        "SELECT c.*, g.verdict AS verdict FROM style_grades g "
        "JOIN style_catches c ON c.style_id = g.style_id "
        "WHERE g.id = (SELECT MAX(g2.id) FROM style_grades g2 WHERE g2.style_id = g.style_id)"
    ).fetchall()
    from ambient.drive import features as _feat
    out = []
    for r in rows:
        d = _styles._as_dict(r)
        # Embed the natural-language PRINCIPLE only. NEVER the signature — it carries the category
        # marker ("style:" vs "procedure:habit:") whose mere presence separates accept/reject as a
        # genre confound (a substring test on it scores AUC 0.98 with zero ML). If principle is
        # absent, humanize the signature slug (drop the "kind:" prefix) so no marker leaks.
        principle = (d.get("principle") or "").strip()
        if not principle:
            principle = (d.get("signature") or "").split(":")[-1].replace("-", " ").strip()
        out.append({"text": principle, "features": _feat.row_features(d),
                    "label": 1 if r["verdict"] == "accept" else 0})
    return out


# --- train / predict / gate -------------------------------------------------

def _store(conn: sqlite3.Connection, payload: dict) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (_META_KEY, json.dumps(payload)))
    conn.commit()


def get_model(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_META_KEY,)).fetchone()
    try:
        return json.loads(row["value"]) if row else {}
    except (TypeError, ValueError):
        return {}


def _revealed_auc(vecs, labels, weights) -> float | None:
    """Honest self-consistency: does revealed behavior even separate in embedding space? Grouped-CV
    (recompute centroids per fold) so it's not in-sample. NOT the promotion gate — just a sanity read."""
    from sklearn.metrics import roc_auc_score
    from sklearn.model_selection import GroupKFold
    if len(labels) < MIN_TRAIN or len(set(labels.tolist())) < 2:
        return None
    # group by rounded margin proxy is unavailable pre-fit; group by text hash is done in train().
    groups = np.arange(len(labels))  # per-row groups → standard CV (no dup-text protection here)
    oof = np.full(len(labels), np.nan)
    for tr, te in GroupKFold(n_splits=min(5, len(labels))).split(vecs, labels, groups):
        if len(set(labels[tr].tolist())) < 2:
            continue
        ec, rc = _centroids(vecs[tr], labels[tr], weights[tr])
        m = _margins(vecs[te], np.asarray(ec), np.asarray(rc))
        oof[te] = m
    mask = ~np.isnan(oof)
    if mask.sum() < 2 or len(set(labels[mask].tolist())) < 2:
        return None
    return float(roc_auc_score(labels[mask], oof[mask]))


def _genre_baseline_auc(gold: list[dict]) -> float | None:
    """Ranking AUC of the TRANSPARENT genre rule: score each gold row by its (kind, source) bucket's
    leave-one-out accept-rate. Detector/what_works accepts vs usual_behavior rejects are near-perfectly
    source-separable, so this baseline is ~0.96 — the model must BEAT it to prove it learned CONTENT
    taste and not just 'which template/source is this' (the accept_rates analog of reward.py)."""
    from sklearn.metrics import roc_auc_score
    y = [g["label"] for g in gold]
    if len(set(y)) < 2:
        return None

    def key(g):
        return (g["features"].get("kind"), g["features"].get("source"))
    scores = []
    for i, g in enumerate(gold):
        same = [gold[j]["label"] for j in range(len(gold)) if j != i and key(gold[j]) == key(g)]
        scores.append(sum(same) / len(same) if same
                      else sum(y[j] for j in range(len(gold)) if j != i) / (len(gold) - 1))
    return round(float(roc_auc_score(y, scores)), 3)


def _gold_auc_ci(margins: np.ndarray, y: np.ndarray) -> tuple[float | None, float | None]:
    """Held-out gold RANKING AUC (does the model rank real accepts above real rejects?) + a
    stratified-bootstrap 2.5%% lower bound. AUC (not accuracy) is the honest metric: the gold set is
    heavily reject-imbalanced, so accuracy-vs-majority is near-unbeatable and hides a real model. The
    LOWER BOUND is the gate — it guards against a lucky ranking off a thin positive class."""
    from sklearn.metrics import roc_auc_score
    pos, neg = np.where(y == 1)[0], np.where(y == 0)[0]
    if len(pos) < 1 or len(neg) < 1:
        return None, None
    auc = float(roc_auc_score(y, margins))
    rng = np.random.RandomState(0)   # fixed seed → reproducible gate
    boots = []
    for _ in range(_BOOT):
        idx = np.concatenate([rng.choice(pos, len(pos), replace=True),
                              rng.choice(neg, len(neg), replace=True)])
        if len(set(y[idx].tolist())) == 2:
            boots.append(roc_auc_score(y[idx], margins[idx]))
    lb = float(np.percentile(boots, 2.5)) if boots else None
    return round(auc, 3), (round(lb, 3) if lb is not None else None)


def train(conn: sqlite3.Connection) -> dict:
    """Fit centroids + calibration on the revealed corpus; evaluate on the held-out REAL grades."""
    if not semantic.available():
        return {"stored": False, "reason": "ollama unavailable (embeddings required)"}
    rows = _revealed.revealed_rows(conn)
    vecs, labels, weights = _embed_rows(rows)
    if len(labels) < MIN_TRAIN or len(set(labels.tolist())) < 2:
        return {"stored": False, "reason": f"revealed corpus too thin ({len(labels)} rows)"}

    endorsed, rejected = _centroids(vecs, labels, weights)
    ec, rc = np.asarray(endorsed), np.asarray(rejected)
    calib = _fit1d(_margins(vecs, ec, rc), labels.astype(float), weights)

    # Held-out gold: the centroids never saw a gold row → score directly (no LOO).
    gold = _gold_eval_rows(conn)
    gv = [(g, semantic.embed(g["text"])) for g in gold]
    gv = [(g, v) for g, v in gv if v is not None]
    if gv:
        gm = _margins(np.asarray([v for _, v in gv], float), ec, rc)
        gy = np.asarray([g["label"] for g, _ in gv], int)
        auc, auc_lb = _gold_auc_ci(gm, gy)
        # accuracy vs the transparent baseline kept as a DIAGNOSTIC (not the gate — imbalance-broken).
        preds = [(_prob(float(m), calib) >= 0.5) for m in gm]
        acc = round(sum(int(p == (yy == 1)) for p, yy in zip(preds, gy)) / len(gy), 3)
        base = round(_reward._baseline_accuracy([{"features": g["features"], "label": g["label"]}
                                                 for g, _ in gv]), 3)
        genre_auc = _genre_baseline_auc([{"features": g["features"], "label": g["label"]}
                                         for g, _ in gv])
        gold_n, gold_pos = len(gv), int(gy.sum())
    else:
        auc, auc_lb, acc, base, genre_auc, gold_n, gold_pos = None, None, None, None, None, 0, 0

    ev = {"gold_n": gold_n, "gold_pos": gold_pos, "gold_auc": auc, "gold_auc_lb": auc_lb,
          "genre_auc": genre_auc, "gold_accuracy": acc, "baseline": base,
          "revealed_auc": _revealed_auc(vecs, labels, weights),
          "n_train": int(len(labels)), "endorse": int(labels.sum())}
    _store(conn, {"endorsed": endorsed, "rejected": rejected, "calib": list(calib), "eval": ev})
    return {"stored": True, "eval": ev, "promoted": is_promoted(conn)}


def predict(conn: sqlite3.Connection, text: str) -> float | None:
    """Calibrated P(the user endorses this approach). None if no model or ollama down (fail-open)."""
    m = get_model(conn)
    if not m.get("endorsed") or not semantic.available():
        return None
    v = semantic.embed(text)
    if v is None:
        return None
    ec, rc = np.asarray(m["endorsed"]), np.asarray(m["rejected"])
    margin = _margins(np.asarray([v], float), ec, rc)[0]
    return _prob(float(margin), tuple(m.get("calib", (1.0, 0.0))))


def is_promoted(conn: sqlite3.Connection, auc: float = PROMOTE_AUC,
                min_grades: int = MIN_GRADES, min_pos: int = MIN_POS,
                margin: float = PROMOTE_MARGIN) -> bool:
    """True only once the model, on the held-out REAL grades, BOTH (a) ranks above chance by the margin
    (bootstrap AUC lower bound >= 0.60) AND (b) beats the transparent GENRE baseline by the margin — so
    it has demonstrably learned CONTENT taste, not just which template/source a candidate is. Over
    enough verdicts AND enough real accepts. Dormant otherwise — corroboration, never certification."""
    ev = get_model(conn).get("eval", {})
    lb, pt, genre = ev.get("gold_auc_lb"), ev.get("gold_auc"), ev.get("genre_auc")
    n, pos = ev.get("gold_n", 0), ev.get("gold_pos", 0)
    if lb is None or n < min_grades or pos < min_pos:
        return False
    if lb < auc:                                  # (a) not reliably above chance
        return False
    if genre is not None and (pt is None or pt < genre + margin):  # (b) doesn't beat genre confound
        return False
    return True
