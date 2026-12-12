"""The flower metabolism (The Flower, F1) — the continuous selector at the center + the bloom sizing.

The loop's `next_step` was wave-by-wave. The flower's `select_tick` is the CONTINUOUS center: every tick it checks the
stem (kill switch + global ceiling FIRST, then the per-run breaker via loop.next_step), then drains whatever the
concurrent petals have dropped in the pool and CROSS-POLLINATES:
  - candidate  → advance the work-item on its carried evidence (loop.advance_item; verified = cascade AND critic AND
                 separation-of-duty AND execution-grounded — the candidate's raw session log must corroborate the
                 claimed run, because a cascade dict is something the session writes about itself for free). The
                 build petal's output, selected.
  - idea       → a new builder STANCE for the goal (a scout's "what if" becomes a fresh attempt).
  - refutation → a dead-end the whole flower routes around (deadends).
  - node       → a speculator's pre-built next node, staged for the next advance.

Model-free, like engine/loop.py: it DECIDES + records; the harness (/flower skill) does the actual dispatch. Every
petal a candidate carries its own evidence + provenance (built_by/scored_by) + its raw transcript, so the center only
ever selects things that were independently verified AND corroborated by execution.

DELIBERATELY FILESYSTEM-FREE: no `open`, no pathlib, no subprocess, no git. That is what keeps this module's unit
tests trivial and fast, and it is also the safety property — the center cannot touch a repo. Paths (transcripts,
oracle refs) travel through here as opaque STRINGS; reading them belongs to engine/loop.py (transcripts) and the
privileged edges — the MCP server and bin/flower-merge (oracle content, git). Advancing an item to `done` is NOT a
merge; the merge is bin/flower-merge, it is gated on promote_gate.admit, and it targets a flower/ integration
branch — never main.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from ambient.engine import budget, loop as loop_engine
from ambient.store import deadends, flower_control, petal_pool, run as run_store

# bloom sizing → how wide the swarm fans out (F2's substance sensor picks the size; the harness reads this plan)
BLOOM_PLANS = {
    "none": {"builders": 0, "scouts": 0, "critics": 0, "speculators": 0},
    "bud":  {"builders": 1, "scouts": 0, "critics": 1, "speculators": 0},
    "full": {"builders": 4, "scouts": 3, "critics": 4, "speculators": 1},
}


def bloom_plan(size: str) -> dict[str, int]:
    """How many of each petal a bloom of this size opens. Any non-'bud'/'full' input — None, garbage, a non-string
    (critic: 123/{}/[] used to crash on .strip()) — → 'none' (default-deny: never swarm on a guess)."""
    key = str(size).strip().lower() if size is not None else ""
    return dict(BLOOM_PLANS.get(key, BLOOM_PLANS["none"]))


def should_bloom(conn: sqlite3.Connection) -> dict[str, Any]:
    """The STEM check before opening OR continuing any bloom: the kill switch and the whole-flower day ceiling. The
    harness calls this before every dispatch; False → stop. Fail-closed (is_halted / global_exhausted both do)."""
    if flower_control.is_halted(conn):
        return {"ok": False, "reason": "flower is HALTED (kill switch)"}
    g = budget.global_exhausted(conn)
    if g["exhausted"]:
        return {"ok": False, "reason": "global day budget exhausted — " + "; ".join(g["breaches"]), "global": g}
    return {"ok": True}


def select_tick(conn: sqlite3.Connection, run_id: str, *, iteration: int,
                recent_failed_attempts: list[str] | None = None) -> dict[str, Any]:
    """One turn of the continuous center. Order: STEM (halt/global) → per-run breaker+progress (loop.next_step) →
    metabolize the pool (advance verified candidates, reseed from ideas, dead-end refutations, stage nodes). Returns
    the structured plan the harness executes next (what to dispatch) + any halt. Never blocks on a barrier."""
    sb = should_bloom(conn)
    if not sb["ok"]:
        return {"action": "halt", "reason": sb["reason"]}

    step = loop_engine.next_step(conn, run_id, iteration=iteration, recent_failed_attempts=recent_failed_attempts)
    if step["action"] in ("halt", "done"):
        return step

    advanced, reseed_stances, dead_ended, staged_nodes = [], [], [], []

    # Every item is CLAIMED atomically before processing (petal_pool.claim) and processed in isolation: one bad item
    # can't crash the tick, starve the other kinds, or wedge the flower forever, and two overlapping ticks can't
    # double-process it (critic: an unwrapped advance_item on a stale item_id was a permanent poison pill).

    # candidates carry their own evidence + provenance → advance the work-item (verified = cascade+critic+separation)
    for c in petal_pool.unconsumed(conn, run_id, "candidate"):
        if not petal_pool.claim(conn, c["id"]):
            continue                                                    # another tick already took it
        p = c["payload"] if isinstance(c["payload"], dict) else {}
        iid = p.get("item_id") or c["item_id"]
        try:
            if not iid or run_store.get(conn, iid) is None:
                adv = {"status": "skipped", "reason": f"no work-item {iid}"}
            else:
                # require_grounding=True: on the FLOWER path a candidate's green cascade dict is never enough on
                # its own — the raw session log has to corroborate it (engine.loop.execution_grounded). The
                # transcript PATH is passed down as a string; this module never opens it (filesystem-free by
                # design — see the module docstring), engine.loop does the reading.
                adv = loop_engine.advance_item(
                    conn, iid, cascade_result=p.get("cascade_result"), critic_verdict=p.get("critic_verdict"),
                    checkpoint_decision=p.get("checkpoint_decision"),
                    built_by=p.get("built_by"), scored_by=p.get("scored_by"),
                    transcript_path=p.get("transcript_path"), claimed=p.get("claimed"),
                    worktree_branch=p.get("worktree_branch"), require_grounding=True)
        except Exception as e:  # noqa: BLE001 — a malformed candidate is a per-item skip, never a tick crash
            adv = {"status": "errored", "reason": repr(e)}
        advanced.append({"pool_id": c["id"], "item_id": iid, **adv})
        petal_pool.set_outcome(conn, c["id"], {"advanced": adv.get("status")})

    # ideas → new builder stances (cross-pollination: a scout's what-if becomes a fresh attempt)
    for i in petal_pool.unconsumed(conn, run_id, "idea"):
        if not petal_pool.claim(conn, i["id"]):
            continue
        reseed_stances.append({"pool_id": i["id"], "item_id": i["item_id"], "stance": i["payload"]})
        petal_pool.set_outcome(conn, i["id"], {"reseeded": True})

    # refutations → dead-ends the whole flower routes around
    for r in petal_pool.unconsumed(conn, run_id, "refutation"):
        if not petal_pool.claim(conn, r["id"]):
            continue
        pl = r["payload"] if isinstance(r["payload"], dict) else {}
        try:
            deadends.record(conn, {"task_signature": f"flower:{run_id}", "approach": str(pl.get("approach", ""))[:200],
                                   "why_failed": str(pl.get("why_failed") or pl.get("reason") or "refuted")[:400],
                                   "fundamental": int(bool(pl.get("fundamental"))), "source": "flower_critic",
                                   "source_ref": f"flower:{run_id}:{r['id']}"})
        except Exception:  # noqa: BLE001 — a malformed refutation must not sink the tick
            pass
        dead_ended.append({"pool_id": r["id"], "why": pl.get("why_failed") or pl.get("reason")})
        petal_pool.set_outcome(conn, r["id"], {"deadended": True})

    # speculator nodes → staged for the next advance
    for n in petal_pool.unconsumed(conn, run_id, "node"):
        if not petal_pool.claim(conn, n["id"]):
            continue
        staged_nodes.append({"pool_id": n["id"], "node": n["payload"]})
        petal_pool.set_outcome(conn, n["id"], {"staged": True})

    return {"action": step["action"], "reason": step["reason"], "ready": step.get("ready", []),
            "advanced": advanced, "reseed_stances": reseed_stances, "dead_ended": dead_ended,
            "staged_nodes": staged_nodes, "progress": step.get("progress"),
            "pool": petal_pool.counts(conn, run_id)}
