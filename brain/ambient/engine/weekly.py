"""Phase 2 — the honest mirror: a weekly review comparing where your hours
ACTUALLY went vs what you say matters. Read-only proposal.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter

from ambient.config import paths
from ambient.engine import daily_stats


def _stated_priorities() -> dict | None:
    """Optional target mix the user sets in config.json, e.g.
    {"dealflow": 40, "building": 20, "comms": 15, ...} (percent of work time)."""
    try:
        cfg = json.loads((paths().data_dir / "config.json").read_text())
        sp = cfg.get("stated_priorities")
        return sp if isinstance(sp, dict) and sp else None
    except Exception:  # noqa: BLE001
        return None


def weekly_summary(conn: sqlite3.Connection, days: int = 7) -> dict | None:
    rows = daily_stats.get_range(conn, days)
    if not rows:
        return None
    by_cat: Counter = Counter()
    active = deepwork = meeting = thrash = 0
    longest = 0
    for d in rows:
        active += d.get("active_minutes", 0)
        deepwork += d.get("deepwork_minutes", 0)
        meeting += d.get("meeting_minutes", 0)
        thrash += d.get("thrash_count", 0)
        longest = max(longest, d.get("longest_block_minutes", 0))
        for k, v in (d.get("time_by_category") or {}).items():
            by_cat[k] += v
    total = sum(by_cat.values()) or 1
    actual_pct = {k: round(100 * v / total) for k, v in by_cat.most_common()}
    worked = [d for d in rows if d.get("active_minutes")]
    summary = {
        "days": len(rows),
        "active_hours": round(active / 60, 1),
        "deepwork_hours": round(deepwork / 60, 1),
        "meeting_hours": round(meeting / 60, 1),
        # Facts, not a composite: typical day's deep work, the week's best stretch,
        # and how often work actually broke for non-work.
        "avg_deepwork_minutes": round(deepwork / len(worked)) if worked else 0,
        "longest_block_minutes": longest,
        "thrash_count": thrash,
        "time_by_category_pct": actual_pct,
    }
    sp = _stated_priorities()
    if sp:
        summary["priority_gaps"] = sorted(
            ({"category": c, "stated_pct": t, "actual_pct": actual_pct.get(c, 0),
              "gap": actual_pct.get(c, 0) - t} for c, t in sp.items()),
            key=lambda g: g["gap"])  # most-underspent first
    return summary
