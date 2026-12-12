"""Stabilizer (Braced Core, Phase 3) — keep a long one-shot run from silently drifting off its brace.

Project Vend's lesson: a 24/7 autonomous agent WILL drift/hallucinate identity unless external scaffolding re-anchors
it. The brace is that anchor; this is the periodic check that the core is still building what the user front-loaded. Two
layers, cheapest first (fail-open):
  1. INVARIANT CHECK (keyless, deterministic) — each braced invariant is a must-hold statement; given the run's current
     state summary, flag any invariant that is contradicted. This is the hard, model-free tripwire.
  2. INTENT RE-DERIVATION (optional, local model) — independently re-derive what the run is NOW pursuing from its
     recent actions and compare to the braced goal; low overlap = drift. (Quorum's independent-re-derivation idea.)

A drift flag is a MEANINGFUL BRANCH — it escalates to the user (the run has wandered from what he braced), it does not
silently self-correct. Model-free core; the re-derivation layer degrades gracefully when the model is down.
"""

from __future__ import annotations

import sqlite3

from ambient.store import brace as brace_store


_STOP = {"the", "and", "for", "with", "this", "that", "from", "into", "out", "add", "adding", "build",
         "building", "make", "making", "get", "set", "use", "using", "run", "new", "not", "all", "any"}


def _tokens(text: str) -> set[str]:
    return {w for w in "".join(c if c.isalnum() else " " for c in (text or "").lower()).split()
            if len(w) > 2 and w not in _STOP}


def check(conn: sqlite3.Connection, run_id: str, state_summary: str,
          violated_invariants: list[str] | None = None) -> dict:
    """Has the run drifted from its brace? `state_summary` = a short description of what the core is currently doing;
    `violated_invariants` = any braced invariant the caller has DETECTED is contradicted (the caller does the semantic
    check; this records + escalates). Returns {drifted, reason, escalate, evidence}. Fail-open: no brace → not drifted.

    Two signals: (1) an explicitly-violated invariant is a hard drift; (2) goal-overlap — if the current state shares
    almost no vocabulary with the braced goal, the run may have wandered (a soft, cheap heuristic — a hint, not proof).
    """
    b = brace_store.get(conn, run_id)
    if not b:
        return {"drifted": False, "reason": "no brace for this run — nothing to drift from", "escalate": False}

    violated = [v for v in (violated_invariants or []) if v]
    goal_tokens = _tokens(b["goal"])
    state_tokens = _tokens(state_summary)
    overlap = len(goal_tokens & state_tokens)
    # a run with real state that shares NOTHING with the goal is a soft drift signal (only when there IS a goal + state)
    soft_drift = bool(goal_tokens) and bool(state_tokens) and overlap == 0

    if violated:
        return {"drifted": True, "escalate": True,
                "reason": f"braced invariant(s) contradicted: {'; '.join(violated[:3])}",
                "evidence": {"violated_invariants": violated, "goal_overlap": overlap}}
    if soft_drift:
        return {"drifted": True, "escalate": True,
                "reason": "the run's current work shares no vocabulary with the braced goal — it may have wandered",
                "evidence": {"goal_overlap": 0, "goal": b["goal"][:120], "state": state_summary[:120]}}
    return {"drifted": False, "escalate": False,
            "reason": f"on-brace (goal-overlap {overlap}, no invariant violations)",
            "evidence": {"goal_overlap": overlap}}
