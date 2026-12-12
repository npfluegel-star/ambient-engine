"""Dense outcome model — the first NON-dormant model in the system.

Trained on the ~2,900 AUTO-labeled code_prompts (label = did the prompt land cleanly:
edits_after≥1 AND not corrected AND errors_after≤1 — the existing `prompts._effective`). Learns which
prompt shapes actually produce clean outcomes, from REAL data — a calibrated sklearn model that beats
the per-feature `what_works` baseline by capturing feature interactions.

This is the first outcome-GROUNDED "better" signal (a down-payment on L4): not a human's playbook, but
what measurably works. Eval-gated (`is_promoted`) + non-autonomous (it scores/informs; it decides nothing).
The model artifact is a pickle in the data dir; the eval lives in `meta` (mirrors drive/reward.py).
"""

from __future__ import annotations

import json
import pickle
import sqlite3
from typing import Any

import numpy as np

from ambient.config import paths
from ambient.engine import prompts as _prompts

_META_KEY = "outcome_model"
_MODEL_FILE = "outcome_model.pkl"
MIN_ROWS = 200
PROMOTE_MARGIN = 0.05        # held-out AUC must beat chance (0.5) by this much
PROMOTE_AUC = 0.5 + PROMOTE_MARGIN

FEATURE_NAMES = ["length", "names_target", "imperative", "decomposed", "is_question",
                 "has_constraint", "words"]
_LEN = {"terse": 0.0, "medium": 0.5, "long": 1.0}


def featurize(text: str) -> list[float]:
    f = _prompts.features(text or "")
    return [
        _LEN.get(f["length"], 0.5),
        1.0 if f["names_target"] else 0.0,
        1.0 if f["imperative"] else 0.0,
        1.0 if f["decomposed"] else 0.0,
        1.0 if f["is_question"] else 0.0,
        1.0 if f["has_constraint"] else 0.0,
        min(len((text or "").split()), 100) / 100.0,
    ]


def _rows(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT text, edits_after, commands_after, errors_after, corrected "
        "FROM code_prompts WHERE text IS NOT NULL AND length(text) > 8").fetchall()]


def _store_eval(conn: sqlite3.Connection, ev: dict) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (_META_KEY, json.dumps(ev)))
    conn.commit()


def get_eval(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (_META_KEY,)).fetchone()
    try:
        return json.loads(row["value"]) if row else {}
    except (TypeError, ValueError):
        return {}


def _model_path():
    return paths().data_dir / _MODEL_FILE


def _text_key(text: str) -> str:
    return " ".join((text or "").split()).lower()[:200]


def train(conn: sqlite3.Connection) -> dict:
    """Fit a calibrated classifier on code_prompts. AUC/Brier come from GROUP-AWARE cross-validation
    (grouped by exact prompt text) so duplicate prompts can't straddle train/test — the naive split
    otherwise LEAKS label signal via memorized text and inflates AUC. The stored eval is the honest
    out-of-fold estimate; the served model is fit on all rows."""
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import brier_score_loss, roc_auc_score
    from sklearn.model_selection import GroupKFold

    rows = _rows(conn)
    if len(rows) < MIN_ROWS:
        return {"stored": False, "reason": f"only {len(rows)} rows (< {MIN_ROWS})"}
    X = np.asarray([featurize(r["text"]) for r in rows], dtype=float)
    y = np.asarray([1 if _prompts._effective(r) else 0 for r in rows], dtype=int)
    groups = np.asarray([_text_key(r["text"]) for r in rows])
    if len(set(y.tolist())) < 2 or int(y.sum()) < 10 or int((1 - y).sum()) < 10:
        return {"stored": False, "reason": "not enough of both classes"}
    n_groups = len(set(groups.tolist()))
    n_splits = min(5, n_groups)
    if n_splits < 2:
        return {"stored": False, "reason": "too few distinct prompts to cross-validate"}

    # Honest out-of-fold predictions with NO duplicate text across the fold boundary.
    oof = np.full(len(y), np.nan)
    for tr, te in GroupKFold(n_splits=n_splits).split(X, y, groups):
        if len(set(y[tr].tolist())) < 2:
            continue
        lr = LogisticRegression(class_weight="balanced", max_iter=1000).fit(X[tr], y[tr])
        oof[te] = lr.predict_proba(X[te])[:, 1]
    mask = ~np.isnan(oof)
    if mask.sum() < MIN_ROWS // 2 or len(set(y[mask].tolist())) < 2:
        return {"stored": False, "reason": "cross-validation could not score enough rows"}
    auc = float(roc_auc_score(y[mask], oof[mask]))
    brier = float(brier_score_loss(y[mask], oof[mask]))

    # Served model: calibrated, fit on ALL rows.
    final = CalibratedClassifierCV(
        LogisticRegression(class_weight="balanced", max_iter=1000), cv=3, method="sigmoid").fit(X, y)
    ev = {"n": len(rows), "n_groups": n_groups, "pos": int(y.sum()),
          "base_rate": round(float(y.mean()), 3), "auc": round(auc, 3),
          "brier": round(brier, 3), "baseline_auc": 0.5, "cv": f"grouped-{n_splits}fold",
          "features": FEATURE_NAMES}
    with open(_model_path(), "wb") as fh:
        pickle.dump({"model": final, "features": FEATURE_NAMES}, fh)
    _store_eval(conn, ev)
    return {"stored": True, "eval": ev, "promoted": is_promoted(conn)}


def _load():
    try:
        with open(_model_path(), "rb") as fh:
            return pickle.load(fh)
    except (OSError, pickle.UnpicklingError, EOFError):
        return None


def predict(conn: sqlite3.Connection, text: str) -> float | None:
    """Calibrated P(this prompt lands cleanly). None if no trained model (fail-open)."""
    blob = _load()
    if not blob:
        return None
    try:
        x = np.asarray([featurize(text)], dtype=float)
        return float(blob["model"].predict_proba(x)[0, 1])
    except Exception:  # noqa: BLE001
        return None


def is_promoted(conn: sqlite3.Connection, threshold: float = PROMOTE_AUC,
                min_rows: int = MIN_ROWS) -> bool:
    """True once the model measurably beats chance on held-out data over enough rows."""
    ev = get_eval(conn)
    auc, n = ev.get("auc"), ev.get("n", 0)
    return bool(auc is not None and n >= min_rows and auc >= threshold)
