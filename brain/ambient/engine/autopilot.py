"""Autopilot — the periodic maintenance that makes the Deeper-Dream governance self-firing (no manual calls).

The always-on brain daemon already performs the EARNED autonomous actions every ~10 min (engine.autonomy.run_pass)
and expires catches. This adds the housekeeping that keeps the self-improvement layer live WITHOUT the user calling
anything:

  1. UNIFY negative-knowledge — fold fundamental dead_ends into the versioned capability archive (idempotent).
  2. LEARN from real outcomes — reconcile the existing autonomy_log into the quantified per-class ladder
     (store.action_trust): an autonomous action that has SURVIVED un-undone past a stabilisation window is a real
     'approved' signal for its action-class; one that was undone is an 'undone' signal. This is what lets
     action_autonomy + the reversibility router graduate a class on EVIDENCE instead of a hand-set rung — fed
     automatically from what the twin actually did. (Confidence is deliberately NOT fabricated here, so
     reconciliation alone can't push a class to auto — it only builds the accept/undo record.)
  3. SUMMARISE what's queued for the user (pending rubric proposals, archive coverage, classes nearing auto) so the
     session-brief hook can SURFACE it passively.

Fail-open + idempotent: a watermark in `meta` prevents double-counting; every step is wrapped so a failure here
never disturbs the daemon. Model-free.
"""

from __future__ import annotations

import sqlite3

from ambient.store import action_trust, capability

_WATERMARK = "autopilot.reconciled_log_id"      # highest autonomy_log.id already folded into action_trust
STABILIZE_DAYS = 1.0                            # an autonomous action un-undone this long counts as 'approved'


def _meta_get_int(conn: sqlite3.Connection, key: str) -> int:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    try:
        return int(row[0]) if row and row[0] is not None else 0
    except (ValueError, TypeError):
        return 0


def _meta_set(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def reconcile_autonomy_outcomes(conn: sqlite3.Connection) -> int:
    """Fold matured autonomy_log rows into the per-class trust ladder. An action is 'matured' once it's older than
    the stabilisation window (so a quick undo is still counted as undone). Idempotent via the id watermark.
    Returns how many outcomes were recorded."""
    last = _meta_get_int(conn, _WATERMARK)
    try:
        rows = conn.execute(
            "SELECT id, action, undone FROM autonomy_log WHERE id > ? "
            "AND julianday('now') - julianday(ts) >= ? ORDER BY id",
            (last, STABILIZE_DAYS)).fetchall()
    except sqlite3.OperationalError:
        return 0                                    # no autonomy_log yet
    n = 0
    # EXACTLY-ONCE: each row's outcome AND its watermark advance commit together, per row. If the batch is
    # interrupted mid-way (SQLITE_BUSY from the co-resident MCP server, or a deploy kill), every row already
    # counted has its watermark persisted too — so the next tick resumes past it and never re-counts it.
    for r in rows:
        log_id, action, undone = r[0], (r[1] or "").strip(), r[2]
        if action:
            action_trust.record_outcome(conn, action, "undone" if undone else "approved", commit=False)
            n += 1
        _meta_set(conn, _WATERMARK, log_id)
        conn.commit()                               # outcome (if any) + watermark advance land atomically
    return n


def _rubric_pending(conn: sqlite3.Connection) -> int:
    try:
        from ambient.store import rubric
        return len(rubric.pending(conn))
    except Exception:                               # noqa: BLE001 — surfacing must never break maintenance
        return 0


def summarize(conn: sqlite3.Connection) -> dict:
    """A read-only snapshot of what the self-improvement layer has queued for the user — for the session brief."""
    from ambient.engine import action_autonomy
    classes = []
    try:
        for r in conn.execute("SELECT action_class FROM action_trust ORDER BY proposed DESC").fetchall():
            v = action_autonomy.action_autonomy(conn, r[0])
            classes.append({"action_class": r[0], "level": v["level"]})
    except sqlite3.OperationalError:
        pass
    return {
        "capability_coverage": capability.coverage(conn) if hasattr(capability, "coverage") else None,
        "rubric_proposals_pending": _rubric_pending(conn),
        "action_classes": classes,
        "auto_earned": [c["action_class"] for c in classes if c["level"] == "auto"],
    }


def maintain(conn: sqlite3.Connection) -> dict:
    """Run the periodic self-improvement housekeeping. Safe to call every daemon tick — each step is idempotent and
    isolated. Returns a summary of what it did + what's queued. NEVER raises (the daemon must not be disturbed)."""
    out: dict = {}
    for name, fn in (("dead_ends_synced", lambda: capability.sync_dead_ends(conn)),
                     ("outcomes_reconciled", lambda: reconcile_autonomy_outcomes(conn))):
        try:
            out[name] = fn()
        except Exception as exc:                    # noqa: BLE001 — fail-open, never disturb the daemon
            out[name] = f"skipped: {exc}"
    try:
        conn.commit()
    except Exception:                               # noqa: BLE001
        pass
    try:
        out["queued"] = summarize(conn)
    except Exception as exc:                        # noqa: BLE001
        out["queued"] = f"skipped: {exc}"
    return out
