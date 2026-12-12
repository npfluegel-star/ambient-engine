"""Autonomous ambition / goal-raising (Aggressive Waymo, Phase E) — do MORE than asked, safely.

Today the ceiling MEASURES where the user under-executes ('go bigger') but only NUDGES. Aggressive: after the asked-for
build is oracle-certified, spend spare cycles building a BOLDER adjacent version — a harder test, a stronger invariant,
a cleaner architecture — as a competing branch, and OFFER it already-built. POET's minimal-criterion band keeps it
honest: the bolder version must be buildable-and-verifiable, not fantasy; the taste-surrogate is the anti-slop filter
so goal-raising can't drift into gold-plating; the oracle is the hard gate.

This engine owns: the bolder proposal (seeded from the ceiling's real under-executed frontier moves) + the ADMISSION
gate. Fail-closed: a bolder version is offered to the user ONLY if it (1) VERIFIED (passed the oracle), (2) the
taste-surrogate did NOT flag it as slop/over-engineering, and (3) it's in the minimal-criterion band (it actually
built + is verifiable). Any miss → not offered (a failed bold bet is a free discard, never shipped). Keyless.
"""

from __future__ import annotations

import sqlite3


def bolder_brief(conn: sqlite3.Connection, goal: str) -> dict:
    """Propose a bolder adjacent version of `goal`, seeded from the ceiling's real under-executed frontier moves
    (engine.ceiling — what the user endorses but under-does). Returns {goal, bolder, frontier_moves}. Honest: if the
    ceiling has no live signal, the bolder bet is a generic 'raise one axis' — not a fabricated grand vision."""
    # `ceiling.digest` returns a LIST of {technique, rung, gap, recent_consistency, frontier_move}.
    # This used to call `.get()` on it behind a bare `except Exception`, so it raised AttributeError
    # on every call and silently yielded []. It failed identically whether or not the ceiling had a
    # signal, which is why it went unnoticed — keep the except narrow so the next one surfaces.
    moves: list[dict] = []
    try:
        from ambient.engine import ceiling
        moves = ceiling.digest(conn) or []
    except (ImportError, sqlite3.Error):
        moves = []
    lead = (moves[0].get("frontier_move") if moves else None) or (
        "raise one axis: a stronger invariant, a harder property test, or a cleaner seam")
    # `ceiling_context` folds this in with no goal argument on purpose — a fold that only fires when the
    # caller remembers to pass something is the same orphan one level down. So the no-goal case has to
    # read as a sentence: it rendered "a bolder adjacent version of «»" on the live Stop path.
    subject = f"«{goal.strip()}»" if (goal or "").strip() else "the work you just finished"
    return {"goal": goal, "frontier_moves": moves,
            "bolder": f"Build a bolder adjacent version of {subject} — apply the frontier move you under-execute: "
                      f"{lead}. It must still fully satisfy the original goal AND pass the oracle; if it can't be "
                      "built + verified in the spare budget, drop it (a failed bold bet is discarded, never shipped)."}


def admit(verified: bool, taste_flagged: bool, buildable: bool) -> dict:
    """The bolder version is OFFERED to the user only if fail-closed ALL hold: verified (passed the oracle), NOT
    taste_flagged (the taste-surrogate didn't call it slop/over-engineering), and buildable (it actually built + is
    verifiable — POET's minimal-criterion band, not fantasy). Returns {offer, reason}."""
    ok = (verified is True) and (taste_flagged is not True) and (buildable is True)
    if ok:
        return {"offer": True, "reason": "bolder version verified + within taste + buildable — offer it already-built"}
    why = []
    if verified is not True:
        why.append("did not pass the oracle")
    if taste_flagged is True:
        why.append("taste-surrogate flagged it as slop/over-engineering")
    if buildable is not True:
        why.append("not in the minimal-criterion band (couldn't build/verify it)")
    return {"offer": False, "reason": "not offered — " + "; ".join(why) + " (a failed bold bet is discarded)"}
