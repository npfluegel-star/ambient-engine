"""Flower escalation surfacing (The Flower, F5-prerequisite) — a bloom's escalations reach the user, not a dead transcript.

The ~2-touchpoint model assumes the driver's `loop_report` gets SEEN. Unattended (or just when the user isn't watching a
transcript), an escalation/halt/dead-item would rot. This routes it into the surface he ALREADY drains — the `catches`
table (menubar / `/ambient`) — reusing `store/catches.insert`, no new notification channel. Deduped per run so a
bloom escalates ONCE, not on every tick. Model-free; fires only when the run genuinely `needs_human`.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ambient.store import catches


def surface(conn: sqlite3.Connection, report: dict) -> str | None:
    """Emit a catch for a bloom that needs the user, from a `loop.run_report`. Returns the catch_id, or None if the run is
    clean (needs_human=False) or already surfaced (deduped on run_id). Only genuine escalation/halt/dead/blocked/
    over-budget states surface — a healthy bloom stays silent."""
    if not isinstance(report, dict) or not report.get("needs_human"):
        return None
    run_id = str(report.get("run_id") or "unknown")

    reasons = []
    if report.get("escalated"):
        reasons.append(f"{len(report['escalated'])} escalated (meaningful branch — your call)")
    if report.get("dead"):
        reasons.append(f"{len(report['dead'])} gave up")
    if report.get("blocked"):
        reasons.append(f"{len(report['blocked'])} blocked behind an escalation")
    if (report.get("budget") or {}).get("exhausted"):
        reasons.append("BUDGET EXHAUSTED — the flower halted")
    rationale = "; ".join(reasons) or "unresolved work"

    bundle: dict[str, Any] = {
        "catch_id": f"flower-{run_id}",
        "trigger": "flower_escalation",
        "headline": f"🌸 Flower run '{run_id}' needs you — {report.get('summary', rationale)}",
        "rationale": rationale,
        "summary": report.get("summary"),
        "suggested_prompt": f"Review flower run '{run_id}': {rationale}. See loop_report('{run_id}').",
    }
    try:
        return catches.insert(conn, bundle, None, dedup_key=f"flower:{run_id}")
    except Exception:  # noqa: BLE001 — surfacing must never crash the driver; a dropped catch is better than a crash
        return None
