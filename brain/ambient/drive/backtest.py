"""Backtest the positive style detectors over real session history.

The eval harness for the `drive/` spine (dogfooding measure-don't-eyeball): run every style
detector over ~/.claude/projects/**/*.jsonl and report, per technique, how often its context
was present and how consistently the user did the move — plus sample evidence — so the detectors
are MEASURED before anything is built live on top of them. Model-free.

Usage:
    python -m ambient.drive.backtest [--projects DIR] [--samples N] [--min-lines N]
"""

from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

from ambient.corner.parse import parse_session
from ambient.drive.detectors import STYLE_TECHNIQUES
from ambient.drive.mine import (
    MIN_APPLICABLE, MIN_CONSISTENCY, MIN_FREQUENCY, _good_evidence,
)


def iter_sessions(projects: Path, min_lines: int):
    for p in sorted(projects.rglob("*.jsonl")):
        try:
            if sum(1 for _ in open(p, encoding="utf-8", errors="replace")) < min_lines:
                continue
        except OSError:
            continue
        yield p


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--projects", default=str(Path.home() / ".claude" / "projects"))
    ap.add_argument("--samples", type=int, default=3)
    ap.add_argument("--min-lines", type=int, default=20)
    args = ap.parse_args(argv)

    projects = Path(args.projects)
    if not projects.exists():
        print(f"no projects dir at {projects}", file=sys.stderr)
        return 1

    n_sessions = 0
    n_sidechain = 0
    tally = {t.name: {"good": 0, "miss": 0, "na": 0,
                      "evidence": collections.deque(maxlen=args.samples)}
             for t in STYLE_TECHNIQUES}
    for path in iter_sessions(projects, args.min_lines):
        s = parse_session(path)
        if s.is_sidechain:
            n_sidechain += 1
            continue
        n_sessions += 1
        for tech in STYLE_TECHNIQUES:
            v = tech.outcome_fn(s)
            tally[tech.name][v] += 1
            if v == "good":
                tally[tech.name]["evidence"].append((s.session_id, _good_evidence(tech.name, s)))

    print(f"\n=== drive backtest — {n_sessions} of YOUR sessions "
          f"(>= {args.min_lines} lines; {n_sidechain} subagent transcripts excluded) ===\n")
    if not n_sessions:
        return 0
    for tech in STYLE_TECHNIQUES:
        t = tally[tech.name]
        good, miss, appn = t["good"], t["miss"], t["good"] + t["miss"]
        cons = good / appn if appn else 0.0
        would = (appn >= MIN_APPLICABLE and good >= MIN_FREQUENCY and cons >= MIN_CONSISTENCY)
        mark = "✓ would surface" if would else "· below gate"
        print(f"● {tech.name} (rung {tech.rung}): good {good} / applicable {appn} "
              f"(consistency {cons:.0%})   {mark}")
        for sid, ev in list(t["evidence"]):
            print(f"    · {ev}  ({sid[:8]})")
        print()
    print(f"gate: applicable>={MIN_APPLICABLE}, good>={MIN_FREQUENCY}, consistency>={MIN_CONSISTENCY}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
