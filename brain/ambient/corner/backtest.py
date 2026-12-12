"""Backtest the Corner's detectors over real session history.

Runs every detector over ~/.claude/projects/**/*.jsonl and reports, per technique,
how often it fires and a random sample of fires so the user can eyeball precision. This IS
the eval harness (dogfooding measure-don't-eyeball): we measure the detectors before
building anything live on top of them.

Usage:
    python -m ambient.corner.backtest [--projects DIR] [--samples N] [--min-lines N]
"""

from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

from .detectors import detect
from .parse import parse_session


def iter_sessions(projects: Path, min_lines: int):
    for p in sorted(projects.rglob("*.jsonl")):
        try:
            # cheap size gate: skip trivially short sessions
            if sum(1 for _ in open(p, encoding="utf-8", errors="replace")) < min_lines:
                continue
        except OSError:
            continue
        yield p


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--projects", default=str(Path.home() / ".claude" / "projects"))
    ap.add_argument("--samples", type=int, default=4, help="fire samples to show per technique")
    ap.add_argument("--min-lines", type=int, default=20, help="skip sessions shorter than this")
    args = ap.parse_args(argv)

    projects = Path(args.projects)
    if not projects.exists():
        print(f"no projects dir at {projects}", file=sys.stderr)
        return 1

    n_sessions = 0
    n_sidechain = 0
    fires: dict[str, list] = collections.defaultdict(list)  # technique -> [(sid, evidence, cwd)]
    for path in iter_sessions(projects, args.min_lines):
        s = parse_session(path)
        if s.is_sidechain:
            n_sidechain += 1
            continue  # spawned subagent transcript — not the user, don't coach it
        n_sessions += 1
        for sig in detect(s):
            fires[sig.technique].append((s.session_id, sig.evidence, s.cwd))

    print(f"\n=== Corner backtest — {n_sessions} of YOUR sessions "
          f"(>= {args.min_lines} lines; {n_sidechain} subagent transcripts excluded) ===\n")
    if not n_sessions:
        return 0
    # deterministic "sample" without RNG: even spread across the fire list
    for tech in sorted(fires, key=lambda t: -len(fires[t])):
        hits = fires[tech]
        rate = 100.0 * len(hits) / n_sessions
        print(f"● {tech}: fired in {len(hits)}/{n_sessions} sessions ({rate:.1f}%)")
        if hits:
            step = max(1, len(hits) // max(1, args.samples))
            for sid, ev, cwd in hits[::step][:args.samples]:
                proj = Path(cwd).name if cwd else "?"
                print(f"    · [{proj}] {ev}  ({sid[:8]})")
        print()

    silent = n_sessions - len({sid for hits in fires.values() for sid, _, _ in hits})
    print(f"(no signal in ~{silent} sessions — the Corner stays quiet on those)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
