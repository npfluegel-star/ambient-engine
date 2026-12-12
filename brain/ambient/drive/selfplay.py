"""Self-play: near-miss regularizer + active-learning surfacing (cub-selfplay idiom).

Two roles, both model-free/deterministic:
  1. near_misses(): synthetic perturbations of accepted styles labeled by RULE (drop a good
     style's consistency below the gate → it's no longer a durable style → reject). These are a
     REGULARIZER for the reward model — low confidence, provenance='synthetic', and they are
     NEVER gold and NEVER enter the eval set (labels.eval_set is gold-only).
  2. contested(): active learning — which proposed candidates would teach the model most if
     graded (the ones it's most uncertain about). rank.py surfaces these first.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ambient.drive import features as feat
from ambient.store import styles

SYNTH_CONFIDENCE = 0.3
_LOW_CONSISTENCY = 0.4   # below the MIN_CONSISTENCY gate — "does it, but not durably"


def near_misses(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Rule-labeled synthetic rows around the decision boundary. Derived from ACCEPTED styles:
    the same style with consistency dropped below the gate is, by definition, NOT a durable
    style → a synthetic reject. Teaches the boundary without inventing gold."""
    out = []
    for r in styles.accepted(conn, limit=200):
        fd = feat.row_features(r)
        if fd.get("consistency") is None:
            continue
        nm = dict(fd)
        nm["consistency"] = _LOW_CONSISTENCY
        out.append({"features": nm, "label": 0, "weight": SYNTH_CONFIDENCE,
                    "provenance": "synthetic", "signature": f"synthetic:{r.get('signature')}"})
    return out


def contested(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> set[str]:
    """style_ids the reward model is most uncertain about (predicted accept-prob near 0.5) —
    grading these teaches the most. Empty if the model isn't promoted (nothing to be unsure with)."""
    from ambient.drive import reward
    if not reward.is_promoted(conn):
        return set()
    out = set()
    for r in rows:
        p = reward.predict(conn, feat.row_features(r))
        if p is not None and 0.4 <= p <= 0.6:
            out.add(r.get("style_id"))
    return out
