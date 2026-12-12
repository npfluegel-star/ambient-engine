"""Tournament engine (Aggressive Waymo, Phase B) — same-task best-of-N: generate abundantly, verify-select.

The direct cash-out of the strong verifier (Large Language Monkeys: coverage scales with N; the catch is "can you
pick the winner" — the user's oracle removes it). For a competition-worthy task, this engine owns the POLICY: it emits N
DIVERSE implementation briefs (distinct approaches to the SAME task), and — after the orchestrator builds each in an
isolated worktree and the caller scores it through the cascade + critic — it SELECTS the elite and says which losers'
ideas to harvest. Fail-closed: only a VERIFIED candidate (passed the cascade, not critic-refuted) can win; an
all-failed tournament has no winner (honest — retry or escalate, don't ship a loser).

The actual N-way build is the harness's job (Agent isolation='worktree', like scouts) — this is keyless: briefs +
scoring + selection + the program-database ledger (store.tournament).
"""

from __future__ import annotations

import math
import sqlite3

from ambient.engine import scouts
from ambient.store import tournament as store

# distinct implementation STANCES — diversity is what makes the coverage curve pay (island-model intuition).
_STANCES = [
    ("mvp", "the simplest thing that fully meets the spec — fewest moving parts, no speculative generality"),
    ("performance", "optimize the hot path — the fastest / lowest-overhead implementation"),
    ("robust", "the most defensive — handles every edge case, degrades gracefully, hardest to break"),
    ("clean", "the cleanest abstraction — most readable + reusable, mirrors existing repo patterns"),
    ("minimal_deps", "fewest dependencies — reuse what's already in the codebase, add nothing new"),
    ("extensible", "the most extensible — a clear seam for the likely next requirement"),
    ("data_first", "design the data model / interface first, then the smallest logic that satisfies it"),
    ("proven", "port a known-good pattern from elsewhere in the repo or the standard library"),
    ("defensive_test", "test-first — write the property/tests, then the minimal code that passes them"),
    ("lean", "ruthless YAGNI — delete everything not strictly required by the spec"),
]


def briefs(task: str, n: int = 8) -> list[dict]:
    """N diverse full-implementation briefs for the SAME task — each a distinct stance, so the population covers the
    solution space (not N variations of one idea). N clamped to [2, 10] (the aggressive dial)."""
    if not (task or "").strip():
        raise ValueError("task is required")
    n = max(2, min(int(n), 10))
    out = []
    for i in range(n):
        key, stance = _STANCES[i % len(_STANCES)]
        out.append({"stance": key, "task": task, "task_signature": scouts.task_signature(task),
                    "instruction": f"Implement the task with this STANCE: {stance}. Build it fully in your worktree, "
                                   "run the tests, and report {approach, branch, summary}. Diversity is the point — "
                                   "commit to your stance, don't hedge toward the others."})
    return out


def _safe_conf(val) -> float:
    try:
        c = float(val)
        return c if 0.0 <= c <= 1.0 else 0.5   # out-of-range / NaN → neutral
    except (TypeError, ValueError):
        return 0.5


def _critic_affirmed(cv) -> bool:
    """The critic must AFFIRMATIVELY pass the candidate — absence is NOT a pass. A missing/empty critic verdict, a
    refutation, or a 'fail' verdict all fail this (closes the 'skip the critic and win on cascade alone' hole)."""
    if not isinstance(cv, dict) or not cv:
        return False
    if cv.get("refuted") is True or cv.get("verdict") == "fail":
        return False
    # An EXPLICIT affirmative verdict is required — a bare confidence number with no verdict (a partial/malformed/
    # timed-out critic call) is NOT a pass. (Audit breach #5: {"confidence": 0.9} used to affirm; absence ≠ pass.)
    return cv.get("verdict") == "pass"


def score(cascade_result: dict, critic_verdict: dict | None = None) -> dict:
    """Turn a candidate's measured results into a comparable score in [0,1]. VERIFIED requires BOTH: the cascade
    passed AND the critic AFFIRMATIVELY passed it (a present, non-refuting verdict — absence ≠ pass). Only a verified
    candidate scores > 0. score = 0.5 + 0.5·critic_confidence. Returns {score, verified, reason}."""
    passed = bool((cascade_result or {}).get("passed"))
    affirmed = _critic_affirmed(critic_verdict)
    if not (passed and affirmed):
        return {"score": 0.0, "verified": False,
                "reason": "cascade failed" if not passed else "no affirmative critic pass (absence is not a pass)"}
    return {"score": round(0.5 + 0.5 * _safe_conf((critic_verdict or {}).get("confidence", 0.5)), 4),
            "verified": True, "reason": "cascade passed + critic affirmed"}


def select_winner(conn: sqlite3.Connection, tournament_id: int) -> dict:
    """Pick the elite among VERIFIED candidates (highest score) + softmax weights ∝ exp(score) (parent-selection for
    Phase C evolution) + which losers to harvest. If NO candidate is verified, there is no winner — the whole
    population failed (return {winner: None} so the caller retries/escalates, never ships a loser)."""
    cands = store.candidates(conn, tournament_id)
    verified = [c for c in cands if c["verified"] and c["score"] > 0]
    if not verified:
        return {"winner": None, "reason": "no candidate passed verification — the whole population failed",
                "candidates": len(cands)}
    winner = max(verified, key=lambda c: c["score"])
    exps = {c["id"]: math.exp(c["score"]) for c in verified}
    z = sum(exps.values()) or 1.0
    weights = {cid: round(e / z, 4) for cid, e in exps.items()}
    losers = [c for c in verified if c["id"] != winner["id"]]
    return {"winner": winner, "softmax_weights": weights,
            "harvest": [{"approach": c["approach"], "score": c["score"]} for c in losers],
            "verified_count": len(verified), "total": len(cands)}


def harvest_losers(conn: sqlite3.Connection, task: str, losers: list[dict]) -> int:
    """Deposit the losing candidates' approaches into the scout idea pool — a losing full implementation is still a
    real explored path worth remembering. Returns how many landed."""
    ideas = [{"kind": "alt_path", "idea_text": f"[tournament loser] {l['approach']}",
              "rationale": f"a verified competing implementation that scored {l.get('score')}",
              "testable_gain": "an alternative approach already built + verified once"} for l in losers if l.get("approach")]
    return scouts.deposit(conn, task, ideas, proposer="tournament")
