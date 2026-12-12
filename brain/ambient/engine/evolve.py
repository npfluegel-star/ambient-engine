"""Evolution — best-of-N becomes a breeding population (Aggressive Waymo, Phase C; AlphaEvolve/FunSearch).

A single tournament is one generation. This engine provides the POLICY PRIMITIVES an orchestrator composes into a
multi-generation loop: pick parents by softmax over fitness (exp(score) — imitate the high scorers), seed the next
generation's briefs from those parents (gradient-free improvement by imitation), decide when a stagnant island should
RESET from the champion, and decide when the run has CONVERGED. HONEST SCOPE: the multi-generation LOOP itself and the
island PARTITIONING are the orchestrator's job (like the tournament dispatch) — this module is the set of pure
decision functions it calls, NOT a self-running island engine, and there is no island table in the store. Each
generation is a tournament (store.tournament); the champion/elite archive is qd_archive.

The safety invariant is inherited unchanged and airtight (the evaluator could not breach it): only VERIFIED candidates
can be parents or champions — evolution can only breed from what the oracle already passed. Keyless.
"""

from __future__ import annotations

import math
import sqlite3

from ambient.engine import scouts
from ambient.store import tournament as tstore

RESET_PATIENCE = 2       # generations an island can stagnate before it's reset from the champion
CONVERGE_PATIENCE = 3    # generations the GLOBAL best can stagnate before we stop (diminishing returns)
IMPROVE_EPS = 1e-4


def select_parents(candidates: list[dict], k: int) -> list[dict]:
    """Softmax parent-selection ∝ exp(score) over the VERIFIED candidates (imitate the high scorers, but keep some
    diversity — a lower scorer still has a chance). Returns up to k parents, best-first; deterministic (no RNG — we
    take the top-k by softmax weight, which for our purposes is top-k by score, but the weights are exposed for a
    stochastic caller). Only verified candidates are eligible (evolution breeds only from oracle-passed work)."""
    verified = [c for c in candidates if c.get("verified") and c.get("score", 0) > 0]
    if not verified:
        return []
    z = sum(math.exp(c["score"]) for c in verified) or 1.0
    ranked = sorted(verified, key=lambda c: c["score"], reverse=True)
    for c in ranked:
        c["_weight"] = round(math.exp(c["score"]) / z, 4)
    return ranked[:max(1, k)]


def seed_next_generation(conn: sqlite3.Connection, prev_tournament_id: int, task: str, k: int = 8) -> list[dict]:
    """Briefs for the next generation, each seeded from a softmax-selected PARENT of the previous generation — the
    LLM is asked to improve on that parent's approach (imitation + mutation), which is how a program-database evolves.
    Falls back to fresh tournament briefs if there are no verified parents yet (generation 0)."""
    from ambient.engine import tournament
    parents = select_parents(tstore.candidates(conn, prev_tournament_id), k)
    if not parents:
        return tournament.briefs(task, k)
    briefs = []
    for i in range(max(2, min(int(k), 10))):
        parent = parents[i % len(parents)]
        briefs.append({
            "task": task, "task_signature": scouts.task_signature(task), "parent_approach": parent["approach"],
            "parent_score": parent["score"],
            "instruction": f"IMPROVE on this parent approach (which scored {parent['score']} last generation):\n"
                           f"  «{parent['approach']}»\n"
                           "Keep what made it strong, fix its weakness, and push one axis further. Build it fully in "
                           "your worktree, run the tests, report {approach, branch, summary}. Do NOT just restate the "
                           "parent — evolve it."})
    return briefs


def best_score(conn: sqlite3.Connection, tournament_id: int) -> float:
    """The generation's champion score (0 if none verified)."""
    cs = [c["score"] for c in tstore.candidates(conn, tournament_id) if c.get("verified")]
    return max(cs) if cs else 0.0


def should_reset_island(history: list[float]) -> bool:
    """An island whose best hasn't improved in RESET_PATIENCE generations is stagnant — reseed it from the champion."""
    if len(history) <= RESET_PATIENCE:
        return False
    recent = history[-(RESET_PATIENCE + 1):]
    return max(recent) - recent[0] <= IMPROVE_EPS


def converged(global_best_history: list[float]) -> bool:
    """Stop when the GLOBAL best hasn't improved for CONVERGE_PATIENCE generations (diminishing returns — spend the
    aggression budget elsewhere)."""
    if len(global_best_history) <= CONVERGE_PATIENCE:
        return False
    recent = global_best_history[-(CONVERGE_PATIENCE + 1):]
    return max(recent) - recent[0] <= IMPROVE_EPS
