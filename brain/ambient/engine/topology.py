"""Orchestration topology → outcome analysis (Track B — instrument now, learn later).

The transcript parser (enrich/claude_code.py) now records HOW a session was driven — fan-out (subagent
spawns), concurrency (parallel tool turns), and plan-gates (ExitPlanMode) — alongside the existing
outcome signal in code_prompts (did prompts land clean). This module JOINS the two and reports, honestly,
whether a topology relates to cleaner outcomes.

It is deliberately NOT a model and NOT a learner. A read-only probe over the live data showed the
signal is real in direction (plan-mode/fan-out → cleaner) but WEAK and UNDERPOWERED (n≈34 sessions,
r≈0.15–0.30, not significant). So this reports correlations with an explicit significance/underpowered
flag — it informs; it decides nothing and promotes nothing. The learner stays dormant until the signal
is both powered (enough sessions) and survives confound control. Pure-Python (no ML lib): honest stats,
not a trained scorer.
"""

from __future__ import annotations

import math
import sqlite3

from ambient.engine import prompts as _prompts

MIN_PROMPTS = 3          # a session needs a few prompts for a meaningful clean-rate
_FEATURES = ("agents", "parallel_turns", "max_parallel", "plan_gates")


def session_rows(conn: sqlite3.Connection, min_prompts: int = MIN_PROMPTS) -> list[dict]:
    """Per session: topology (code_sessions) joined to outcome (mean prompt clean-rate)."""
    topo = {r["session_id"]: dict(r) for r in conn.execute(
        "SELECT session_id, agents, parallel_turns, max_parallel, plan_gates, prompts "
        "FROM code_sessions")}
    by_sess: dict[str, list[dict]] = {}
    for r in conn.execute(
            "SELECT session_id, edits_after, commands_after, errors_after, corrected "
            "FROM code_prompts"):
        by_sess.setdefault(r["session_id"], []).append(dict(r))
    out = []
    for sid, ps in by_sess.items():
        if sid not in topo or len(ps) < min_prompts:
            continue
        clean = sum(_prompts._effective(p) for p in ps) / len(ps)
        out.append({**{k: topo[sid].get(k, 0) for k in _FEATURES},
                    "n_prompts": len(ps), "clean_rate": clean})
    return out


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    syy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sxx == 0 or syy == 0:
        return None
    return sxy / (sxx * syy)


def _residualize(xs: list[float], zs: list[float]) -> list[float]:
    """Residuals of xs after removing the linear fit on zs (for partial correlation)."""
    n = len(xs)
    mz = sum(zs) / n
    szz = sum((z - mz) ** 2 for z in zs)
    if szz == 0:
        return [x - sum(xs) / n for x in xs]
    mx = sum(xs) / n
    slope = sum((x - mx) * (z - mz) for x, z in zip(xs, zs)) / szz
    intercept = mx - slope * mz
    return [x - (slope * z + intercept) for x, z in zip(xs, zs)]


def _partial(xs: list[float], ys: list[float], zs: list[float]) -> float | None:
    """Correlation of xs and ys after controlling for zs (residual-on-residual)."""
    return _pearson(_residualize(xs, zs), _residualize(ys, zs))


def _significant(r: float | None, n: int) -> bool:
    """Rough |r| > 2/sqrt(n) ≈ p<0.05 two-sided. Honest gate on 'is this even real'. MUST be fed the
    CONFOUND-CONTROLLED (partial) correlation, not the raw r — a signal that's purely a session-length
    confound has a high raw r but a partial-r that fails this bar, and it must NOT be called significant."""
    return r is not None and n >= 4 and abs(r) > 2.0 / math.sqrt(n)


def report(conn: sqlite3.Connection, min_prompts: int = MIN_PROMPTS) -> dict:
    """Honest topology→outcome correlations with a significance/underpowered flag. Informs only."""
    rows = session_rows(conn, min_prompts)
    n = len(rows)
    if n < 4:
        return {"n_sessions": n, "underpowered": True,
                "note": "too few joined sessions to say anything", "features": {}}
    clean = [r["clean_rate"] for r in rows]
    length = [float(r["n_prompts"]) for r in rows]
    feats = {}
    for k in _FEATURES:
        xs = [float(r[k]) for r in rows]
        r_raw = _pearson(xs, clean)
        r_ctrl = _partial(xs, clean, length)      # control for session length
        # Significance is judged on the CONFOUND-CONTROLLED correlation: a pure length confound (high
        # raw r, low partial r) must not be flagged significant / drop the underpowered guard.
        feats[k] = {"r": round(r_raw, 3) if r_raw is not None else None,
                    "r_controlled_for_length": round(r_ctrl, 3) if r_ctrl is not None else None,
                    "significant": _significant(r_ctrl, n)}
    return {"n_sessions": n, "min_prompts": min_prompts,
            "underpowered": not any(f["significant"] for f in feats.values()),
            "sessions_with_fan_out": sum(1 for r in rows if r["agents"] >= 1),
            "features": feats,
            "note": "informational only — no learner; direction may be real but power is low"}
