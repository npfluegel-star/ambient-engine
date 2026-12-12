"""Per-action-class trust — the QUANTIFIED autonomy ladder (Deeper Dream, Pillar 6).

The existing autonomy ladder (engine/autonomy.py) grants ONE global rung. Doneyli's running system showed the
next rung: promote autonomy PER ACTION-CLASS on a numeric protocol — an action type graduates from "propose"
to "auto-execute" only once its OWN track record clears explicit thresholds (enough approvals, a low edit rate,
high confidence, low undo rate), and a hard NEVER-list of irreversible/outward actions can never auto no matter
the stats. So "draft an internal note" can earn autonomy while "push" / "send email" structurally cannot.

Model-free store: one row per action_class accumulating the outcomes the user renders (approved as-is / accepted
with edits / rejected / later undone) + confidence. The engine (engine/action_autonomy.py) reads these into a
propose-vs-auto verdict. Trust is per-class, measured, and reversible — an undo pushes the class back down.
"""

from __future__ import annotations

import sqlite3
from typing import Any

OUTCOMES = ("approved", "edited", "rejected", "undone")

_ENSURE = """
CREATE TABLE IF NOT EXISTS action_trust (
    action_class      TEXT PRIMARY KEY,
    proposed          INTEGER NOT NULL DEFAULT 0,   -- times this action-class was proposed and reviewed
    approved          INTEGER NOT NULL DEFAULT 0,   -- accepted AS-IS (the strong signal)
    edited            INTEGER NOT NULL DEFAULT 0,   -- accepted but the user edited it first
    rejected          INTEGER NOT NULL DEFAULT 0,
    undone            INTEGER NOT NULL DEFAULT 0,   -- accepted then later reversed (trust-destroying)
    sum_edit_distance REAL NOT NULL DEFAULT 0,      -- to average how MUCH he edits (small edits ~ trust)
    n_edit            INTEGER NOT NULL DEFAULT 0,
    sum_confidence    REAL NOT NULL DEFAULT 0,
    n_confidence      INTEGER NOT NULL DEFAULT 0,
    updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
"""


def ensure(conn: sqlite3.Connection) -> None:
    conn.executescript(_ENSURE)


def record_outcome(conn: sqlite3.Connection, action_class: str, outcome: str,
                   edit_distance: float | None = None, confidence: float | None = None,
                   commit: bool = True) -> None:
    """Record the user's verdict on one proposed action. outcome ∈ OUTCOMES. `undone` reverses a prior accept
    (it does NOT re-increment proposed). edit_distance (0..1) is logged for `edited`; confidence for either accept.
    Pass commit=False to fold this into a caller's transaction (e.g. atomic outcome+watermark in autopilot)."""
    ensure(conn)
    o = (outcome or "").strip().lower()
    if o not in OUTCOMES:
        raise ValueError(f"outcome must be one of {OUTCOMES}, got {outcome!r}")
    conn.execute("INSERT INTO action_trust (action_class) VALUES (?) ON CONFLICT(action_class) DO NOTHING",
                 (action_class,))
    if o != "undone":
        conn.execute("UPDATE action_trust SET proposed = proposed + 1 WHERE action_class=?", (action_class,))
    conn.execute(f"UPDATE action_trust SET {o} = {o} + 1, "
                 "updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE action_class=?", (action_class,))
    if o == "edited" and edit_distance is not None:
        conn.execute("UPDATE action_trust SET sum_edit_distance=sum_edit_distance+?, n_edit=n_edit+1 "
                     "WHERE action_class=?", (float(edit_distance), action_class))
    if o in ("approved", "edited") and confidence is not None:
        conn.execute("UPDATE action_trust SET sum_confidence=sum_confidence+?, n_confidence=n_confidence+1 "
                     "WHERE action_class=?", (float(confidence), action_class))
    if commit:
        conn.commit()


def stats(conn: sqlite3.Connection, action_class: str) -> dict[str, Any] | None:
    ensure(conn)
    row = conn.execute("SELECT * FROM action_trust WHERE action_class=?", (action_class,)).fetchone()
    return dict(row) if row else None


def all_stats(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    ensure(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM action_trust ORDER BY proposed DESC").fetchall()]
