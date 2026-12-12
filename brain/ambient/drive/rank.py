"""Ranking for the style queue.

v1 (this phase): order candidates by the RAW measured axes — consistency, then frequency,
then effectiveness — each surfaced to the user, never collapsed into a composite score. This is
the deliberate "ground in data, no invented index" ordering.

Growth path (Phase 3): learn the user's grading function from the style_grades gold set
(store.styles.accept_rates → a calibrated, eval-gated reward model). That learner will only
ever REORDER this queue; it will never promote — grade_style stays the sole path to accepted.
"""

from __future__ import annotations

import sqlite3
from typing import Any


def rank_key(row: dict[str, Any]) -> tuple[float, float, float]:
    """Sort key over the raw measured axes (higher is better → negated)."""
    return (-(row.get("consistency") or 0.0),
            -(row.get("frequency") or 0),
            -(row.get("effectiveness") or 0.0))


def rank(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order the review queue. When the reward model has EARNED promotion, order by predicted
    accept-probability with the model's most-uncertain (contested) candidates surfaced FIRST
    (active learning — grading those teaches the most). Otherwise fall back to the transparent
    raw-axes sort, so behavior is unchanged while the model is dormant. Never promotes."""
    from ambient.drive import features as feat, reward, selfplay
    if not reward.is_promoted(conn):
        return sorted(rows, key=rank_key)
    contested = selfplay.contested(conn, rows)

    def key(r):
        p = reward.predict(conn, feat.row_features(r))
        return (0 if r.get("style_id") in contested else 1, -(p if p is not None else 0.0))

    return sorted(rows, key=key)


def describe(row: dict[str, Any]) -> str:
    """A one-line, all-axes-visible summary (no composite number)."""
    parts = [f"freq={row.get('frequency')}/{row.get('applicable_n')}"]
    if row.get("consistency") is not None:
        parts.append(f"consistency={row['consistency']}")
    if row.get("effectiveness") is not None:
        parts.append(f"lift={row['effectiveness']}")
    return f"[{row.get('kind')}] {row.get('signature')}  ({', '.join(parts)})"
