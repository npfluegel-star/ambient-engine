"""Self-mirror — per-technique consistency over time. Is the user internalizing his styles?

The Corner's north star is skill acquisition (make him reach for the higher-rung move, then
fade as he internalizes it). This measures it: for each endorsed style, consistency bucketed by
week, and whether it's rising / steady / falling. Model-free.
"""

from __future__ import annotations

import datetime
import sqlite3
from pathlib import Path
from typing import Any

from ambient.corner.parse import parse_session
from ambient.drive.detectors import TECHNIQUE_BY_NAME
from ambient.store import styles

_RISE = 0.05  # min consistency delta (first→last solid week) to call a direction


def _week_key(ts: float) -> str:
    y, w, _ = datetime.date.fromtimestamp(ts).isocalendar()
    return f"{y}-W{w:02d}"


def recent_sessions_timed(window: int = 200, min_lines: int = 20) -> list[tuple[float, Any]]:
    """(file mtime, parsed Session) for the most-recent non-sidechain sessions."""
    projects = Path.home() / ".claude" / "projects"
    if not projects.exists():
        return []
    files = sorted(projects.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for p in files:
        try:
            if sum(1 for _ in open(p, encoding="utf-8", errors="replace")) < min_lines:
                continue
        except OSError:
            continue
        s = parse_session(p)
        if s.is_sidechain:
            continue
        out.append((p.stat().st_mtime, s))
        if len(out) >= window:
            break
    return out


def style_trends(conn: sqlite3.Connection, timed_sessions: list | None = None,
                 window: int = 200, weeks: int = 8) -> dict[str, Any]:
    """Per accepted, session-detectable style: weekly consistency series + direction.
    `timed_sessions` (list of (timestamp, Session)) injectable for tests."""
    styles.ensure(conn)
    if timed_sessions is None:
        timed_sessions = recent_sessions_timed(window)
    names = {a["signature"][len("style:"):] for a in styles.accepted(conn, limit=200)
             if a.get("signature", "").startswith("style:") and
             TECHNIQUE_BY_NAME.get(a["signature"][len("style:"):]) is not None}
    out = {}
    for name in sorted(names):
        tech = TECHNIQUE_BY_NAME[name]
        buckets: dict[str, list[int]] = {}
        for ts, s in timed_sessions:
            v = tech.outcome_fn(s)
            if v == "na":
                continue
            b = buckets.setdefault(_week_key(ts), [0, 0])
            b[1] += 1
            if v == "good":
                b[0] += 1
        series = [{"week": wk, "consistency": round(g / n, 3) if n else None, "n": n}
                  for wk, (g, n) in sorted(buckets.items())]
        solid = [b for b in series if b["n"] >= 2]
        direction = None
        if len(solid) >= 2:
            delta = solid[-1]["consistency"] - solid[0]["consistency"]
            direction = "rising" if delta > _RISE else ("falling" if delta < -_RISE else "steady")
        out[name] = {"series": series[-weeks:], "direction": direction}
    return out
