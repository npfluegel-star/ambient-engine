"""Featurization for the plan-scorer (leaf module — no other drive imports).

The NET-NEW piece the L2 spec calls out: drive/features.py's vector is style-candidate axes
(consistency, effectiveness, source one-hots) — meaningless for a PLAN. This turns a plan's
TOPOLOGY dict into a fixed numeric vector over the orchestration-shape axes.

All axes are directly-measured topology counts — no invented composite. Counts are capped +
scaled to ~[0,1] so the pure-Python logistic regression conditions well (same idea as
features.featurize's min(...,50)/50).
"""

from __future__ import annotations

from typing import Any

FEATURE_NAMES = [
    "fan_out_width",         # max concurrent tasks in a wave (parallelism breadth)
    "depth",                 # longest dependency chain (serial depth)
    "parallel_ratio",        # already 0..1 : parallelizable tasks / total
    "verify_gate_count",     # # of verify/review gates in the DAG
    "speculative_branches",  # # of explore-K speculative branches
    "task_count",            # total tasks in the decomposition
]

# Cap (denominator) per raw axis — the scale above which more doesn't change the shape class.
_CAPS = {
    "fan_out_width": 20.0,
    "depth": 20.0,
    "verify_gate_count": 10.0,
    "speculative_branches": 10.0,
    "task_count": 40.0,
}


def row_features(row: dict[str, Any]) -> dict[str, Any]:
    """Extract the raw topology feature dict from a plan row (topology already parsed).

    Accepts both topology-key spellings (`verify_gates` as stored, `verify_gate_count` as the
    feature name) so a raw topology dict and a plan row both flow through cleanly."""
    topo = row.get("topology")
    if not isinstance(topo, dict):
        topo = row  # already a bare topology/feature dict
    return {
        "fan_out_width": topo.get("fan_out_width"),
        "depth": topo.get("depth"),
        "parallel_ratio": topo.get("parallel_ratio"),
        "verify_gate_count": topo.get("verify_gate_count", topo.get("verify_gates")),
        "speculative_branches": topo.get("speculative_branches"),
        "task_count": topo.get("task_count"),
    }


def featurize(fd: dict[str, Any]) -> list[float]:
    """Feature/topology dict -> fixed-order numeric vector aligned to FEATURE_NAMES.

    Robust to a raw topology dict (from plan_conformance) or a row_features dict — reads both
    key spellings and treats a missing/None axis as 0."""
    fd = fd or {}

    def g(*keys: str) -> float:
        for k in keys:
            val = fd.get(k)
            if val is not None:
                return float(val)
        return 0.0

    return [
        min(g("fan_out_width"), _CAPS["fan_out_width"]) / _CAPS["fan_out_width"],
        min(g("depth"), _CAPS["depth"]) / _CAPS["depth"],
        max(0.0, min(g("parallel_ratio"), 1.0)),
        min(g("verify_gate_count", "verify_gates"), _CAPS["verify_gate_count"]) / _CAPS["verify_gate_count"],
        min(g("speculative_branches"), _CAPS["speculative_branches"]) / _CAPS["speculative_branches"],
        min(g("task_count"), _CAPS["task_count"]) / _CAPS["task_count"],
    ]
