"""Decision journal store — the user's deal calls (pass|invest|follow|diligence|track) over
time, for resurfacing + calibration. Local read/write of the user's OWN data only; rows are
written solely via the record_decision / record_decision_outcome MCP tools that interactive
Claude calls on the user's confirmation. The brain's triggers never write here — they propose.
Outcome columns are filled later (by Claude, from Harmonic/Affinity) for the calibration score.
"""

from __future__ import annotations

import sqlite3

from ambient.store import queries as q

DECISIONS = ("pass", "invest", "follow", "diligence", "track")

REVIEW_MIN_DAYS = 90     # don't review a call until the outcome has had time to develop
REVIEW_MAX_DAYS = 540    # ...but don't nag about ancient ones (mirrors COLD_MAX_DAYS idea)


def record(conn: sqlite3.Connection, company: str, decision: str, rationale: str = "",
           confidence: float | None = None, source: str = "claude",
           entity_id: int | None = None) -> int:
    """Log one deal call. Returns 1 if inserted, 0 if invalid or a dup. Validates the
    decision enum so a typo can't pollute the journal."""
    c = (company or "").strip()
    d = (decision or "").strip().lower()
    if not c or d not in DECISIONS:
        return 0
    cur = conn.execute(
        "INSERT OR IGNORE INTO decisions"
        "(entity_id, company, decision, rationale, confidence, source) VALUES (?,?,?,?,?,?)",
        (entity_id, c[:200], d, (rationale or "")[:4000], confidence, source))
    return cur.rowcount


def record_outcome(conn: sqlite3.Connection, decision_id: int, outcome: str,
                   was_right: bool | None = None, source: str = "harmonic") -> bool:
    """Fill the outcome slot of a past decision (written by Claude after verifying what
    actually happened). Bumps review_count."""
    cur = conn.execute(
        "UPDATE decisions SET outcome=?, was_right=?, outcome_source=?, "
        "outcome_date=strftime('%Y-%m-%dT%H:%M:%fZ','now'), review_count=review_count+1 "
        "WHERE id=?",
        (outcome, (None if was_right is None else int(bool(was_right))), source, decision_id))
    return cur.rowcount > 0


def decided_companies(conn: sqlite3.Connection) -> set[str]:
    """Companies that already have a logged decision — the proposer skips these."""
    return {r["company"] for r in
            conn.execute("SELECT DISTINCT company FROM decisions").fetchall()}


def due_for_review(conn: sqlite3.Connection) -> list[dict]:
    """Decisions old enough to check the outcome on, not yet reviewed."""
    rows = conn.execute(
        "SELECT * FROM decisions WHERE outcome IS NULL AND created_at <= ? AND created_at >= ? "
        "ORDER BY created_at",
        (q.ago(REVIEW_MIN_DAYS * 24 * 60), q.ago(REVIEW_MAX_DAYS * 24 * 60))).fetchall()
    return [dict(r) for r in rows]


def calibration_stats(conn: sqlite3.Connection) -> dict:
    """Hit-rate by decision type over REVIEWED decisions (mirror learn.precision)."""
    agg: dict[str, dict] = {}
    for r in conn.execute(
        "SELECT decision, was_right, COUNT(*) c FROM decisions "
        "WHERE outcome IS NOT NULL AND was_right IS NOT NULL GROUP BY decision, was_right"
    ).fetchall():
        b = agg.setdefault(r["decision"], {"right": 0, "wrong": 0})
        b["right" if r["was_right"] else "wrong"] += r["c"]
    out = {}
    for typ, a in agg.items():
        n = a["right"] + a["wrong"]
        out[typ] = {"right": a["right"], "n": n,
                    "hit_rate": round(a["right"] / n, 3) if n else None}
    return out


def summary(conn: sqlite3.Connection) -> dict:
    total = conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
    reviewed = conn.execute(
        "SELECT COUNT(*) FROM decisions WHERE outcome IS NOT NULL").fetchone()[0]
    return {"total": total, "reviewed": reviewed, "pending_review": len(due_for_review(conn)),
            "calibration": calibration_stats(conn)}
