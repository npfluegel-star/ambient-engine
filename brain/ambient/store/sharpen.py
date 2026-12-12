"""Sharpen reps — the anti-entropy layer (Deeper Dream, Pillar 4): the Standard TRAINS the user's taste, not just
enforces it.

Encoding judgment into a system that runs without you is the exact move that erodes it (cognitive surrender /
comprehension debt). The antidote: manufacture deliberate-practice REPS from the user's own decision history — a
prediction→outcome loop that etches taste ("taste = feedback cycles survived"). Each rep withholds a ground-truth
outcome, captures the user's PREDICTION (+ his reasoning), then reveals and scores the delta. Two rep kinds:

  judgment_compare — a CERTIFIED judgment's chosen-vs-rejected shown UNLABELED → "which is stronger, and why?"
                     Comparison is where evaluative judgment is actually forged; a mismatch flags taste-drift.
  episode_predict  — a drive_episode's prior_action → "predict your call (redline/rebuild/pivot/correct/accept)."

WHERE THE VALUE ACTUALLY IS (be honest): the deliberate-practice benefit is the REP itself — re-comparing and
writing the 'why' forces implicit taste into explicit words. That's the training. The `actual` here is the user's OWN
past call re-shown, so `calibration()` measures SELF-CONSISTENCY (can present-the user reproduce a verdict he already
rendered on the same content) — a DRIFT signal, NOT proof his judgment on NEW material improved, and NOT to be
read as "floor rising." A mismatch is a REVIEW flag whose direction (taste evolved / eroded / just misremembered)
is the user's to judge, not automatically "you got better." The true rising-floor signal needs EXTERNAL ground truth
— a rep that predicts an ORACLE outcome (tests/keel-equiv), which arrives with Stage 2's machine oracle.

Model-free store; a rep dedups on source_ref (never re-rep the same item).
"""

from __future__ import annotations

import sqlite3
from typing import Any

_ENSURE = """
CREATE TABLE IF NOT EXISTS sharpen_reps (
    id            INTEGER PRIMARY KEY,
    ts            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    source_kind   TEXT NOT NULL,           -- judgment_compare | episode_predict
    source_ref    TEXT NOT NULL UNIQUE,    -- the judgment/episode key (dedup: never re-rep the same item)
    presented     TEXT NOT NULL,           -- JSON shown to the user (context + options), WITHOUT the answer
    actual        TEXT NOT NULL,           -- the withheld ground truth (which option chosen / the action_class)
    predicted     TEXT,                    -- the user's prediction (NULL until answered)
    predicted_why TEXT,                    -- his reasoning (the rep that forges taste; high-signal on a mismatch)
    correct       INTEGER,                 -- 1/0/NULL — did the prediction match the withheld outcome
    answered_at   TEXT,
    schema_v      INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_sharpen_answered ON sharpen_reps(answered_at);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def create_rep(conn: sqlite3.Connection, r: dict[str, Any]) -> int | None:
    """Insert a withheld-outcome rep. No-op (returns None) if this source_ref was already repped."""
    ensure(conn)
    cur = conn.execute(
        "INSERT INTO sharpen_reps (source_kind, source_ref, presented, actual) VALUES (?,?,?,?) "
        "ON CONFLICT(source_ref) DO NOTHING",
        (r["source_kind"], r["source_ref"], r["presented"], r["actual"]))
    conn.commit()
    return cur.lastrowid if cur.rowcount else None


def pending(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """The oldest un-answered rep (what the user sees next). Returns the presented payload WITHOUT the answer."""
    ensure(conn)
    row = conn.execute(
        "SELECT id, source_kind, source_ref, presented FROM sharpen_reps WHERE answered_at IS NULL "
        "ORDER BY ts LIMIT 1").fetchone()
    return dict(row) if row else None


def record_answer(conn: sqlite3.Connection, rep_id: int, predicted: str, why: str | None = None) -> dict[str, Any]:
    """Record the user's prediction, score it against the withheld outcome, and REVEAL. Returns
    {correct, actual, predicted} — the reveal that closes the prediction→outcome loop."""
    ensure(conn)
    row = conn.execute("SELECT actual FROM sharpen_reps WHERE id=?", (rep_id,)).fetchone()
    if not row:
        return {"error": "no such rep"}
    actual = row[0]
    correct = 1 if (predicted or "").strip().lower() == actual.strip().lower() else 0
    conn.execute(
        "UPDATE sharpen_reps SET predicted=?, predicted_why=?, correct=?, "
        "answered_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
        (predicted, why, correct, rep_id))
    conn.commit()
    return {"correct": bool(correct), "actual": actual, "predicted": predicted}


def calibration(conn: sqlite3.Connection, window: int = 30) -> dict[str, Any]:
    """SELF-CONSISTENCY rate: how often present-the user reproduces his OWN past call on the same re-shown content.
    A drift/consistency signal (a drop = his taste is moving), NOT proof of improvement — the `actual` is his own
    prior verdict, not external ground truth. Reports overall + recent-window so drift is visible. (The metric
    key is named `consistency`, not 'accuracy', on purpose.)"""
    ensure(conn)
    answered = conn.execute("SELECT correct FROM sharpen_reps WHERE answered_at IS NOT NULL "
                            "ORDER BY answered_at").fetchall()
    n = len(answered)
    if not n:
        return {"answered": 0, "consistency": None, "recent_consistency": None}
    overall = sum(r[0] for r in answered) / n
    recent = [r[0] for r in answered[-window:]]
    return {"answered": n, "consistency": round(overall, 3),
            "recent_consistency": round(sum(recent) / len(recent), 3)}


def mismatches(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    """Answered reps where the user's prediction ≠ his own past call — the highest-signal items TO REVIEW: the
    direction (taste evolved / eroded / misremembered) is HIS to judge, not assumed positive. His `predicted_why`
    here is the candidate new taste data — surfaced for his review, not auto-folded into the Standard."""
    ensure(conn)
    return [dict(r) for r in conn.execute(
        "SELECT * FROM sharpen_reps WHERE correct=0 ORDER BY answered_at DESC LIMIT ?", (limit,)).fetchall()]
