"""Verification cascade + risk-proportional depth (Aggressive Waymo, Phase A2).

Two moves that together make N=8-10 competition affordable AND stop the system over-braking:

  1. CASCADE — run verification stages cheapest-first and STOP at the first failure. AlphaEvolve's evaluation cascade:
     tier-0 static (typecheck/compile/lint) kills ~80% of a bold population for near-nothing before any expensive
     tier-2 (the adversarial evaluators + taste-surrogate) runs. This is what lets you set N high without the verifier
     becoming the bottleneck.
  2. RISK-PROPORTIONAL DEPTH — don't verify uniformly. A cheaply-REVERSIBLE, small, familiar change earns the fast lane
     (static + a quick test, SKIP the heavy adversarial gauntlet — the undo backstop covers it); anything irreversible,
     high-scope, or novel gets the full depth. Routed by engine.reversibility.route stakes — the same signal the
     `cub-critic` gate already uses for `high_stakes`. Default-DENY toward full verification: unknown → full.

Model-free: this engine owns the POLICY (which depth, run-cheapest-first, prune-on-fail). The actual stage checks
(the real typecheck / test / adversarial commands) are CALLABLES the caller supplies — the measurement is never
fabricated here (same discipline as the scout/promote gates).
"""

from __future__ import annotations

import sqlite3
from typing import Callable

from ambient.engine import reversibility

STAGES = ("static", "tests", "adversarial")   # cheap → expensive; tier index 0,1,2
SCOPE_FILES_FAST = 3                           # a change touching more files than this doesn't get the fast lane


def depth_for(conn: sqlite3.Connection, action_class: str, files_touched: int = 0, novel: bool = False) -> dict:
    """The max verification tier to run for an action, routed by stakes. Returns {up_to, lane, reason}. Only a
    cheaply-REVERSIBLE, small, familiar change gets the fast lane (up_to=1: static+tests, skip the adversarial tier);
    everything irreversible / high-scope / novel gets the full gauntlet (up_to=2). Fail-safe: any error → full."""
    try:
        # DEFAULT-DENY: the fast lane requires a POSITIVELY-recognised internal op, not merely 'reversible' — because
        # 'reversible' is the fail-open default for any verb the risky-list missed, so an unrecognised outward action
        # ('export_customer_data') would otherwise skip the adversarial tier. is_clearly_internal closes that.
        if not reversibility.is_clearly_internal(action_class):
            return {"up_to": 2, "lane": "full",
                    "reason": "not a recognised-internal reversible op — full adversarial gauntlet (default-deny)"}
    except Exception as exc:  # noqa: BLE001
        return {"up_to": 2, "lane": "full", "reason": f"reversibility unknown ({exc}) — full gauntlet (fail-safe)"}
    if files_touched > SCOPE_FILES_FAST:
        return {"up_to": 2, "lane": "full", "reason": f"large diff ({files_touched}>{SCOPE_FILES_FAST} files) — full"}
    if novel:
        return {"up_to": 2, "lane": "full", "reason": "novel territory — full gauntlet (verify the new precedent hard)"}
    return {"up_to": 1, "lane": "fast", "reason": "reversible + small + familiar — fast lane (static+tests, skip "
                                                  "the adversarial tier; the undo backstop covers it)"}


def run(stages: list[tuple[str, Callable[[], dict]]], up_to: int = 2) -> dict:
    """Run ordered verification stages cheapest-first, STOPPING at the first failure (prune) or at tier `up_to`.
    `stages` = [(name, callable() -> {"passed": bool, ...})]. Returns {passed, failed_at, tiers_run, results} — a
    failing candidate dies at the cheapest tier that catches it, never reaching the expensive ones."""
    results = []
    for i, (name, fn) in enumerate(stages):
        if i > up_to:
            break
        try:
            r = fn() or {}
        except Exception as exc:  # noqa: BLE001 — a stage that crashes is a FAILURE (fail-closed), not a skip
            r = {"passed": False, "error": str(exc)}
        results.append({"stage": name, **r})
        if not r.get("passed"):
            return {"passed": False, "failed_at": name, "tiers_run": i + 1, "results": results}
    return {"passed": True, "failed_at": None, "tiers_run": len(results), "results": results}
