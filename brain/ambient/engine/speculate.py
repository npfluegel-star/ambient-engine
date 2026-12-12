"""Speculative pre-execution (Aggressive Waymo, Phase D) — hide verification latency behind a bold guess.

CPU branch-prediction for build steps: while task A sits in the (slow) verifier, pre-build the DAG's MOST-LIKELY next
node B on a reversible worktree. If A passes and B's assumption held, B is already partway done (commit it); if A is
rejected or B's assumption was wrong, git-discard B — cheap, because it was isolated + reversible. This is aggression
made LOSSLESS (Speculative Actions, arxiv 2510.04371), and the three guards that make it lossless ARE the user's safety
core:
  1. SEMANTIC GUARD — commit B only if the speculated precondition actually held once A resolved (prediction matched).
  2. SAFETY ENVELOPE — only speculate on REVERSIBLE + recognised-INTERNAL work (reversibility.is_clearly_internal).
     NEVER speculate an irreversible/outward action — you can't un-send an email you optimistically fired. Default-deny.
  3. REPAIR PATH — a wrong guess is discarded (the isolated worktree is thrown away); it never touches main.

This engine owns the POLICY (may we speculate? commit or discard?) + the audit ledger; the actual pre-build is the
harness's job (a worktree agent). Keyless. Nothing here can commit an unverified or irreversible change.
"""

from __future__ import annotations

import sqlite3

from ambient.engine import reversibility


def may_speculate(conn: sqlite3.Connection, action_class: str) -> dict:
    """May we PRE-BUILD this predicted next action speculatively? Only if it's cheaply reversible AND a recognised
    internal op (the safety envelope) — so a wrong guess is a free discard. Default-deny: anything outward/irreversible
    or unrecognised → NO (never speculate something you can't take back). Returns {ok, reason}."""
    try:
        if not reversibility.is_clearly_internal(action_class):
            return {"ok": False, "reason": "not a recognised-internal reversible op — cannot speculate (default-deny; "
                                          "a wrong guess must be freely discardable)"}
        rev = reversibility.route(conn, action_class).get("reversibility")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"reversibility unknown ({exc}) — no speculation (fail-safe)"}
    if rev != "reversible":
        return {"ok": False, "reason": f"{rev} action — no speculation (safety envelope)"}
    return {"ok": True, "reason": "reversible + internal — safe to pre-build speculatively (a wrong guess is discarded)"}


def resolve(prediction_matched: bool, speculation_verified: bool) -> dict:
    """Commit the speculative branch, or discard it. COMMIT only if BOTH the prediction held (the speculated
    precondition was true once the current task resolved — the semantic guard) AND the speculative build itself
    verified. Any other combination → DISCARD (the isolated worktree is thrown away; main is never touched).
    Fail-closed: a non-True on either guard discards."""
    commit = (prediction_matched is True) and (speculation_verified is True)
    if commit:
        return {"commit": True, "reason": "prediction held + speculation verified — the pre-built work is kept "
                                          "(latency hidden, losslessly)"}
    why = []
    if prediction_matched is not True:
        why.append("prediction did not hold (the speculated precondition was false)")
    if speculation_verified is not True:
        why.append("speculative build did not verify")
    return {"commit": False, "reason": "DISCARD — " + "; ".join(why) + " (worktree thrown away, main untouched)"}
