"""The label data-program: assemble a weighted, provenance-tagged training set for the reward
model, whose target is the user's ENDORSEMENT (accept/reject grade).

Three provenances, each tagged with a confidence weight:
  - gold     (1.0) — human verdicts from style_grades. The ONLY rows in the eval set.
  - weak     (<1.0) — deterministic labeling functions over UNGRADED candidates (source priors +
                      a static signature→memory map). No embeddings (ground-in-data, auditable).
  - synthetic(low)  — near-miss regularizer from drive/selfplay. Never gold, never in eval.

Honest scope: over today's closed candidate pool, weak+synthetic net only a handful of rows —
real growth comes from MORE DETECTORS (drive/detectors.py), not this file. Instance-level
good/miss data (measuring *doing*, not *endorsing*) is deliberately NOT mixed in here; it lives
in the apps (drive/gap.py).
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ambient.drive import features as feat
from ambient.drive import selfplay
from ambient.store import styles

# Static, auditable map: detector signature -> the promoted memory principle it corresponds to.
# A match is an implicit accept (deterministic; no fuzzy/embedding matching).
SIGNATURE_TO_MEMORY = {
    "style:build-an-eval": "feedback-build-an-eval",
    "style:verify-before-commit": "feedback-verify-before-commit",
    "style:subagent-fan-out": "feedback-fan-out-parallel-agents",
}
WEAK_CONFIDENCE = 0.5
MEMORY_CONFIDENCE = 0.7


def gold_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Human verdicts (style_grades ⋈ style_catches). confidence 1.0. The eval set."""
    styles.ensure(conn)
    # style_grades is append-only (keeps the correction history); the gold set uses only the
    # LATEST verdict per candidate, else a re-grade (accept→reject) would leave a contradictory
    # pair polluting the eval/baseline.
    rows = conn.execute(
        "SELECT c.*, g.verdict AS verdict FROM style_grades g "
        "JOIN style_catches c ON c.style_id = g.style_id "
        "WHERE g.id = (SELECT MAX(g2.id) FROM style_grades g2 WHERE g2.style_id = g.style_id)"
    ).fetchall()
    out = []
    for r in rows:
        d = styles._as_dict(r)
        out.append({"features": feat.row_features(d), "signature": d.get("signature"),
                    "label": 1 if r["verdict"] == "accept" else 0,
                    "weight": 1.0, "provenance": "gold"})
    return out


def _weak_label(row: dict[str, Any]) -> tuple[int, float] | None:
    """A deterministic labeling function → (label, confidence) or None (abstain)."""
    if row.get("signature") in SIGNATURE_TO_MEMORY:
        return 1, MEMORY_CONFIDENCE
    src = row.get("source")
    if src == "usual_behavior":
        return 0, WEAK_CONFIDENCE
    if src == "detector" and (row.get("consistency") or 0) >= 0.9:
        return 1, WEAK_CONFIDENCE
    return None


def weak_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Weak labels over UNGRADED candidates only (graded ones are gold, not weak)."""
    styles.ensure(conn)
    graded = {r["style_id"] for r in conn.execute(
        "SELECT DISTINCT style_id FROM style_grades").fetchall()}
    out = []
    for r in styles.list_by_status(conn, "proposed", limit=500):
        if r["style_id"] in graded:
            continue
        lf = _weak_label(r)
        if lf is None:
            continue
        label, conf = lf
        out.append({"features": feat.row_features(r), "signature": r.get("signature"),
                    "label": label, "weight": conf, "provenance": "weak"})
    return out


def training_set(conn: sqlite3.Connection, include_synthetic: bool = True) -> list[dict[str, Any]]:
    """gold + weak (+ synthetic). Each row: {features, label, weight, provenance}."""
    rows = gold_rows(conn) + weak_rows(conn)
    if include_synthetic:
        rows += selfplay.near_misses(conn)
    return rows


def eval_set(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """GOLD ONLY — the reward model is evaluated exclusively on the user's real verdicts."""
    return gold_rows(conn)


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    ts = training_set(conn)
    by = {}
    for r in ts:
        by[r["provenance"]] = by.get(r["provenance"], 0) + 1
    return {"total": len(ts), "by_provenance": by, "gold": by.get("gold", 0)}
