"""Backtest the judgment miner over real transcript history — measure, don't assert.

Reports per-kind candidate counts + a sample of each so the user can eyeball precision before anything
is built on the mined corpus. Model-free.

Usage: python -m ambient.judgment.backtest [--projects DIR] [--samples N] [--min-lines N]
"""

from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

from ambient.judgment.mine import mine


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--projects", default=str(Path.home() / ".claude" / "projects"))
    ap.add_argument("--samples", type=int, default=4)
    ap.add_argument("--min-lines", type=int, default=20)
    args = ap.parse_args(argv)

    projects = Path(args.projects)
    if not projects.exists():
        print(f"no projects dir at {projects}", file=sys.stderr)
        return 1

    cands = mine(projects, args.min_lines)
    by_kind = collections.defaultdict(list)
    for c in cands:
        by_kind[c["kind"]].append(c)

    print(f"\n=== judgment mining backtest — {len(cands)} candidate(s) across your history ===\n")
    for kind in sorted(by_kind, key=lambda k: -len(by_kind[k])):
        hits = by_kind[kind]
        print(f"● {kind}: {len(hits)} candidate(s)")
        step = max(1, len(hits) // max(1, args.samples))
        for c in hits[::step][:args.samples]:
            print(f"    · {c['steer'][:100]}  ({(c['session_id'] or '')[:8]})")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
