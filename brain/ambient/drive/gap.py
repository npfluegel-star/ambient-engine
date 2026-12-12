"""Corner-closure — the gap between a style the user ENDORSES and what he ACTUALLY does.

The `/style-review` gold tells us which styles the user endorses (accepted). The detectors tell us,
per recent session, whether he actually did the move (good|miss). The GAP between the two is his
highest-value coaching target — e.g. he endorsed fan-out but does it 78% of applicable sessions,
so the missing 22% is where to nudge. This is where the instance-level (doing, not endorsing)
data lives — deliberately separate from the reward model's endorsement target.

Model-free. Complements The Corner (which detects misses); this pairs misses with endorsement.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from ambient.corner.parse import parse_session
from ambient.drive.detectors import TECHNIQUE_BY_NAME
from ambient.store import styles


def recent_sessions(window: int = 60, min_lines: int = 20) -> list:
    """The most-recent `window` non-sidechain Claude Code sessions (by file mtime)."""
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
        out.append(s)
        if len(out) >= window:
            break
    return out


def style_gaps(conn: sqlite3.Connection, sessions: list | None = None,
               window: int = 60) -> list[dict[str, Any]]:
    """For each ACCEPTED, session-detectable style, its recent actual consistency and the gap
    (1 - consistency) = coaching target. Sorted biggest-gap first. `sessions` injectable for tests."""
    styles.ensure(conn)
    if sessions is None:
        sessions = recent_sessions(window)
    out = []
    for a in styles.accepted(conn, limit=200):
        sig = a.get("signature", "")
        if not sig.startswith("style:"):
            continue
        tech = TECHNIQUE_BY_NAME.get(sig[len("style:"):])
        if tech is None:   # e.g. what_works styles have no per-session move
            continue
        good = miss = 0
        for s in sessions:
            v = tech.outcome_fn(s)
            if v == "good":
                good += 1
            elif v == "miss":
                miss += 1
        appn = good + miss
        cons = round(good / appn, 3) if appn else None
        out.append({
            "signature": sig, "principle": a.get("principle"),
            "recent_consistency": cons, "applicable_n": appn,
            "gap": round(1 - cons, 3) if cons is not None else None,
        })
    out.sort(key=lambda r: -(r["gap"] or 0))
    return out
