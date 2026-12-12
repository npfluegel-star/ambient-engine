"""The miner — turn measured signals into grounded style/procedure candidates.

Model-free. Three grounded sources, each candidate carrying its raw measured evidence:

  1. detector aggregation — run the positive style detectors (drive/detectors.py, which reuse
     the Corner's good|miss|na outcome classifiers) across ALL of the user's real sessions. A
     technique that is "good" consistently over enough applicable sessions is a style.
  2. what_works        — prompts.what_works() already computes per-phrasing effectiveness LIFT
     over baseline from real transcript outcomes. Positive-lift patterns become style candidates.
  3. usual_behavior    — behavior.usual_behavior() aggregates recurring app+action habits; the
     high-frequency ones become procedure candidates.

Usage:
    python -m ambient.drive.mine --once     # mine the real store + transcripts, enqueue candidates
    python -m ambient.drive.mine --dry-run   # print what WOULD be enqueued, write nothing
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

from ambient.corner.backtest import iter_sessions
from ambient.corner.parse import parse_session
from ambient.drive.detectors import STYLE_TECHNIQUES, Session

# --- gates (raw, measured; tuned against real history, see drive/backtest.py) ---------
MIN_APPLICABLE = 4       # need the technique's context present in >= this many sessions
MIN_FREQUENCY = 3        # ... and the user did the move in >= this many of them
MIN_CONSISTENCY = 0.6    # ... at >= this good/applicable rate
MAX_PROVENANCE = 25      # cap stored session ids per candidate
MAX_INSTANCES = 5        # sample evidence lines shown

MIN_WW_LIFT = 0.05       # what_works: minimum positive lift over baseline
MIN_WW_N = 8             # ... over at least this many prompts
MIN_HABIT = 12           # usual_behavior: minimum times_seen for a procedure candidate

# SPREAD MODE (de-confound the taste gold set). The normal floors only ever surface each source's above-threshold
# "cream", so every source is label-homogeneous by construction — all detector candidates are strong (the user accepts),
# all cross-source ones weak (the user rejects) — and a (kind,source) genre baseline then out-ranks the taste model,
# keeping it dormant. Spread mode RELAXES the floors so the WITHIN-source gradient surfaces: low-consistency detector
# techniques (the user will likely REJECT — rejects land in the accept-bucket) AND marginal what_works phrasings alongside
# the strong ones (both labels in one source). Candidates keep their REAL measured axes — nothing invented; only what
# gets shown widens. Still floored so pure-noise doesn't surface (needs enough applicable evidence to be gradeable).
SPREAD_MIN_CONSISTENCY = 0.3   # detector: surface techniques the user does only sometimes (the likely-rejects)
SPREAD_MIN_WW_LIFT = 0.0       # what_works: surface flat/marginal phrasings, not just clear winners
SPREAD_MIN_WW_N = 4            # ... over a smaller sample (still enough to be a real, gradeable measurement)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:48] or "x"


def _good_evidence(tech_name: str, s: Session) -> str:
    """One measured, grounded fact about why this session counts as a 'good' for the technique."""
    if tech_name == "subagent-fan-out":
        return f"{len(s.files_edited)} files edited, {s.n_agent} Agent call(s), plan={s.plan_used}"
    if tech_name == "verify-before-commit":
        n_tests = sum(1 for _, c in s.bash_commands if c)
        return f"committed code and ran tests ({len(s.files_edited)} files, {n_tests} bash cmds)"
    if tech_name == "build-an-eval":
        return f"changed behavior-bearing code and built an eval artifact ({len(s.files_edited)} files)"
    if tech_name == "reproduce-before-fix":
        return f"ran a test/repro before the first code edit ({len(s.files_edited)} files)"
    return f"{len(s.files_edited)} files edited"


# --- source 1: detector aggregation across sessions ----------------------------------

def aggregate_detectors(projects: Path, min_lines: int = 20) -> dict[str, dict[str, Any]]:
    """Run every positive style detector over all of the user's non-sidechain sessions and
    tally good / applicable per technique, with sample evidence. Pure measurement."""
    tally: dict[str, dict[str, Any]] = {
        t.name: {"good": 0, "applicable": 0, "good_sessions": [], "instances": []}
        for t in STYLE_TECHNIQUES
    }
    n_sessions = 0
    for path in iter_sessions(projects, min_lines):
        s = parse_session(path)
        if s.is_sidechain:
            continue
        n_sessions += 1
        for tech in STYLE_TECHNIQUES:
            verdict = tech.outcome_fn(s)
            if verdict == "na":
                continue
            slot = tally[tech.name]
            slot["applicable"] += 1
            if verdict == "good":
                slot["good"] += 1
                if len(slot["good_sessions"]) < MAX_PROVENANCE:
                    slot["good_sessions"].append(s.session_id)
                if len(slot["instances"]) < MAX_INSTANCES:
                    slot["instances"].append(
                        {"session_id": s.session_id, "evidence": _good_evidence(tech.name, s)})
    tally["_n_sessions"] = n_sessions  # type: ignore[assignment]
    return tally


def _detector_candidates(tally: dict[str, dict[str, Any]], spread: bool = False) -> list[dict[str, Any]]:
    min_consistency = SPREAD_MIN_CONSISTENCY if spread else MIN_CONSISTENCY
    out = []
    for tech in STYLE_TECHNIQUES:
        slot = tally[tech.name]
        good, appn = slot["good"], slot["applicable"]
        if appn < MIN_APPLICABLE or good < MIN_FREQUENCY:
            continue
        consistency = round(good / appn, 3) if appn else 0.0
        if consistency < min_consistency:
            continue
        out.append({
            "signature": f"style:{tech.name}",
            "kind": tech.kind,
            "source": "detector",
            "principle": tech.label,
            "frequency": good,
            "applicable_n": appn,
            "consistency": consistency,
            "effectiveness": None,
            "provenance": slot["good_sessions"],
            "evidence": {
                "metrics": {"good": good, "applicable_n": appn, "consistency": consistency,
                            "rung": tech.rung},
                "instances": slot["instances"],
                "note": f"{tech.hint} ({good}/{appn} applicable sessions).",
                "phrasing_hint": tech.hint,
            },
        })
    return out


# --- source 2: what_works (measured prompt-phrasing lift) -----------------------------

def _what_works_candidates(conn, spread: bool = False) -> list[dict[str, Any]]:
    from ambient.engine import prompts
    min_lift = SPREAD_MIN_WW_LIFT if spread else MIN_WW_LIFT
    min_n = SPREAD_MIN_WW_N if spread else MIN_WW_N
    try:
        ww = prompts.what_works(conn)
    except Exception:  # noqa: BLE001 — miner is best-effort per source
        return []
    out = []
    for p in ww.get("patterns", []):
        if p.get("lift", 0) < min_lift or p.get("n", 0) < min_n:
            continue
        out.append({
            "signature": f"style:what_works:{_slug(p['pattern'])}",
            "kind": "style",
            "source": "what_works",
            "principle": f"Prompt phrasing that measurably works for you: {p['pattern']}",
            "frequency": p["n"],
            "applicable_n": ww.get("n", p["n"]),
            "consistency": None,
            "effectiveness": p["lift"],
            "provenance": [],
            "evidence": {
                "metrics": {"pattern": p["pattern"], "effective_rate": p.get("effective_rate"),
                            "lift": p["lift"], "n": p["n"], "baseline": ww.get("baseline")},
                "instances": ([{"example": p["example"]}] if p.get("example") else []),
                "note": f"'{p['pattern']}' prompts land at {p.get('effective_rate')} "
                        f"vs {ww.get('baseline')} baseline (+{p['lift']}) over {p['n']} prompts.",
                "phrasing_hint": "A measured prompt-phrasing habit that raises your hit-rate.",
            },
        })
    return out


# --- source 3: usual_behavior (recurring habits -> procedures) ------------------------

def _habit_candidates(conn) -> list[dict[str, Any]]:
    from ambient.engine import behavior
    try:
        ub = behavior.usual_behavior(conn)
    except Exception:  # noqa: BLE001
        return []
    analyzed = ub.get("sessions_analyzed", 0)
    out = []
    for pat in ub.get("patterns", []):
        seen = pat.get("times_seen", 0)
        if seen < MIN_HABIT:
            continue
        app, action = pat.get("app", "?"), pat.get("action", "?")
        out.append({
            "signature": f"procedure:habit:{_slug(app)}:{_slug(action)}",
            "kind": "procedure",
            "source": "usual_behavior",
            "principle": f"You usually {action} in {app} ({pat.get('when', 'regularly')}).",
            "frequency": seen,
            "applicable_n": analyzed,
            "consistency": None,
            "effectiveness": None,
            "provenance": [],
            "evidence": {
                "metrics": {"app": app, "action": action, "times_seen": seen,
                            "typical_hours": pat.get("typical_hours"),
                            "weekdays": pat.get("weekdays")},
                "instances": [],
                "note": f"Observed {seen}× — {action} in {app}, {pat.get('when', 'regularly')}.",
                "phrasing_hint": "A recurring workflow/habit; capture only if it's a reusable procedure.",
            },
        })
    return out


# --- top-level ------------------------------------------------------------------------

def mine(conn, projects: Path | None = None, min_lines: int = 20, spread: bool = False) -> list[dict[str, Any]]:
    """Return all grounded candidates (not yet inserted). Deterministic, model-free. `spread=True` relaxes the
    per-source quality floors so the within-source GRADIENT surfaces (both likely-accepts and likely-rejects in one
    source) — the de-confounding grade-capture path; see the SPREAD_* constants."""
    projects = projects or (Path.home() / ".claude" / "projects")
    candidates: list[dict[str, Any]] = []
    if projects.exists():
        candidates += _detector_candidates(aggregate_detectors(projects, min_lines), spread=spread)
    candidates += _what_works_candidates(conn, spread=spread)
    # usual_behavior→procedure source DISABLED (2026-07-10 review): it surfaced activity
    # labels ("checking-inbox", "caffeinating-session"), not reusable procedures — 0/20 accepted.
    # `_habit_candidates` is kept for a future Phase-3 version that mines real tool-sequence
    # motifs instead of raw session-action labels.
    return candidates


def propose(conn, projects: Path | None = None, min_lines: int = 20, spread: bool = False) -> list[str]:
    """Mine + enqueue. Returns the style_ids actually inserted (dedup drops repeats). `spread=True` surfaces the
    within-source gradient for de-confounding grade capture (Phase 2)."""
    from ambient.store import styles
    styles.ensure(conn)
    inserted = []
    for cand in mine(conn, projects, min_lines, spread=spread):
        sid = styles.insert(conn, cand)
        if sid:
            inserted.append(sid)
    conn.commit()
    return inserted


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Mine grounded driving-style candidates (model-free).")
    ap.add_argument("--once", action="store_true", help="mine + enqueue into the store")
    ap.add_argument("--dry-run", action="store_true", help="print candidates, write nothing")
    ap.add_argument("--projects", default=None, help="Claude Code projects dir")
    ap.add_argument("--min-lines", type=int, default=20)
    args = ap.parse_args(argv)

    from ambient.store import db
    write = args.once and not args.dry_run
    if write:
        db.init()  # idempotent — ensures the style tables exist before we enqueue
    conn = db.connect()
    projects = Path(args.projects) if args.projects else None
    try:
        cands = mine(conn, projects, args.min_lines)
        cands.sort(key=lambda c: (-(c.get("consistency") or 0), -(c.get("frequency") or 0)))
        print(f"=== {len(cands)} grounded candidate(s) ===")
        for c in cands:
            cons = c.get("consistency")
            eff = c.get("effectiveness")
            metrics = f"freq={c['frequency']}/{c['applicable_n']}"
            if cons is not None:
                metrics += f" consistency={cons}"
            if eff is not None:
                metrics += f" lift={eff}"
            print(f"  [{c['kind']:9}] {c['signature']}\n      {metrics}\n      {c['evidence']['note']}")
        if not write:
            print("\n(dry-run — nothing written; pass --once to enqueue)")
            return 0
        from ambient.store import styles
        styles.ensure(conn)
        n = 0
        for c in cands:
            if styles.insert(conn, c):
                n += 1
        conn.commit()
        print(f"\nenqueued {n} new candidate(s) (dedup dropped {len(cands) - n})")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
