"""Orchestration-planner grounding (L2 v1) — assemble the material to propose a multi-agent fan-out
topology the way the user would drive it, at frontier scale (his stated weakness: he only fans out 4-5).

Retrieval + live instruments, NO trained model. Read-only + fail-open: every section is independently
guarded (any failure → that section empty), mirroring engine/drive_like_me.preamble. The GENERATION —
authoring a concrete plan from this bundle — is the LLM's job (the /plan command); this module only
supplies grounded material + the plan vocabulary + the honest caveats.

Honest by construction: the topology→outcome signal is underpowered and there is no trained plan-scorer
yet, so the bundle is presented as SUGGESTIONS-with-weak-backing, never validated optima.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Callable

# The 6-axis plan vocabulary a proposed topology is expressed in (mirrors drive/plan_features).
PLAN_AXES = {
    "fan_out_width": "max concurrent subagents in a wave (parallelism breadth — go wide where slices are independent)",
    "depth": "longest dependency chain (serial stages)",
    "parallel_ratio": "0..1: parallelizable tasks / total",
    "verify_gate_count": "# of verify/review gates (tests, adversarial check — the evaluator discipline)",
    "speculative_branches": "# explore-K speculative branches (L3: divergent framings explored in parallel)",
    "task_count": "total tasks in the decomposition",
}

CAVEATS = (
    "These are SUGGESTIONS with measured-but-weak backing, not validated optima: the topology→outcome "
    "signal is underpowered (n≈39, not significant) and there is no trained plan-scorer yet. Ground the "
    "plan in the user's judgment + the measured prompt-lifts; present tradeoffs, don't assert an optimum."
)


def _safe(fn: Callable, default: Any) -> Any:
    try:
        return fn()
    except Exception:  # noqa: BLE001 — every section is best-effort; a failure just empties it
        return default


def grounding(conn: sqlite3.Connection, task: str) -> dict[str, Any]:
    """Assemble the read-only grounding bundle for proposing an orchestration plan for `task`.

    Sections: task-relevant judgments (semantic+keyword), the CLEAN certified taste oracle (preferred,
    may be empty early), measured topology priors (flagged underpowered), prompt-phrasing lifts, the
    endorsed-but-under-executed frontier moves, the plan vocabulary, and the honest caveats."""
    from ambient.engine import drive_like_me, topology
    from ambient.engine import prompts as prompts_engine
    from ambient.store import judgments

    task = (task or "").strip()
    rel = _safe(lambda: drive_like_me.relevant(conn, task), {"matches": [], "recent": []})
    certified = _safe(lambda: judgments.certified(conn, limit=50), [])
    topo = _safe(lambda: topology.report(conn), {})
    ww = _safe(lambda: prompts_engine.what_works(conn), {})
    frontier = _safe(lambda: drive_like_me.frontier(conn), [])

    return {
        "task": task,
        # judgments genuinely relevant to THIS task (retrieval over the full corpus)
        "relevant_judgments": rel.get("matches", []),
        # the clean, the user-CERTIFIED taste oracle (highest trust; empty until /judgment-review runs)
        "certified_taste": [{k: c.get(k) for k in ("kind", "context", "steer", "rejected", "why")}
                            for c in certified],
        # measured topology→clean-rate priors, honestly flagged
        "topology_priors": {
            "features": topo.get("features", {}),
            "n_sessions": topo.get("n_sessions", 0),
            "underpowered": topo.get("underpowered", True),
            "reading": "directional prior only" if topo.get("underpowered", True) else "measured signal",
        },
        # measured prompt-phrasing lifts (how to phrase the sub-agent prompts inside the plan)
        "prompt_lifts": (ww.get("patterns") or [])[:6],
        # endorsed-but-under-executed frontier moves (measured style-gaps ∩ the Corner playbook)
        "frontier_moves": frontier,
        # the 6-axis vocabulary the proposed topology must be expressed in
        "plan_vocabulary": PLAN_AXES,
        "caveats": CAVEATS,
    }


def render(bundle: dict[str, Any]) -> str:
    """Compact human-readable rendering of a grounding bundle (for injection / display)."""
    lines = [f"Orchestration grounding for: {bundle.get('task', '')!r}", ""]
    ct = bundle.get("certified_taste") or []
    rj = bundle.get("relevant_judgments") or []
    if ct:
        lines.append(f"the user's CERTIFIED taste ({len(ct)}):")
        lines += [f"  · [{c.get('kind')}] {c.get('steer', '')[:90]}" for c in ct[:6]]
    if rj:
        lines.append(f"Relevant past judgments ({len(rj)}):")
        lines += [f"  · [{m.get('kind')}] {m.get('steer', '')[:90]}" for m in rj[:6]]
    fm = bundle.get("frontier_moves") or []
    if fm:
        lines.append("Endorsed-but-under-executed frontier moves:")
        lines += [f"  · {m.get('technique')} (rung {m.get('rung')}, gap {m.get('gap')})" for m in fm]
    tp = bundle.get("topology_priors") or {}
    if tp.get("features"):
        sig = ", ".join(f"{k}:r={v.get('r')}" for k, v in tp["features"].items() if v.get("r") is not None)
        lines.append(f"Topology priors ({tp.get('reading')}, n={tp.get('n_sessions')}): {sig}")
    lifts = bundle.get("prompt_lifts") or []
    if lifts:
        lines.append("Prompt-phrasing lifts: "
                     + "; ".join(f"{p.get('feature', p.get('pattern', '?'))} {p.get('lift', '')}" for p in lifts[:5]))
    lines += ["", "Express the plan in: " + ", ".join(PLAN_AXES), "", bundle.get("caveats", "")]
    return "\n".join(lines)
