"""Shared featurization for the style reward model (leaf module — no other drive imports).

Turns a style_catches row into the raw feature dict, and the feature dict into a numeric
vector. Kept separate so labels/selfplay/reward/rank can all use it without import cycles.
All measured axes — no invented composite.
"""

from __future__ import annotations

from typing import Any

FEATURE_NAMES = [
    "consistency", "effectiveness", "appn_scaled", "rung",
    "is_detector", "is_what_works", "is_usual", "is_style",
]


def row_features(row: dict[str, Any]) -> dict[str, Any]:
    """Extract the raw feature fields from a style_catches row dict (evidence already parsed)."""
    ev = row.get("evidence") or {}
    metrics = ev.get("metrics") if isinstance(ev, dict) else {}
    rung = (metrics or {}).get("rung", 3)
    return {
        "consistency": row.get("consistency"),
        "effectiveness": row.get("effectiveness"),
        "frequency": row.get("frequency") or 0,
        "applicable_n": row.get("applicable_n") or 0,
        "source": row.get("source"),
        "kind": row.get("kind"),
        "rung": rung,
    }


def featurize(fd: dict[str, Any]) -> list[float]:
    """Feature dict -> fixed-order numeric vector aligned to FEATURE_NAMES."""
    cons = fd.get("consistency")
    if cons is None:
        appn = fd.get("applicable_n") or 0
        freq = fd.get("frequency") or 0
        cons = (freq / appn) if appn else 0.5
    src = fd.get("source")
    kind = fd.get("kind")
    return [
        float(cons),
        float(fd.get("effectiveness") or 0.0),
        min(fd.get("applicable_n") or 0, 50) / 50.0,
        float(fd.get("rung") or 3) / 5.0,
        1.0 if src == "detector" else 0.0,
        1.0 if src == "what_works" else 0.0,
        1.0 if src == "usual_behavior" else 0.0,
        1.0 if kind == "style" else 0.0,
    ]
