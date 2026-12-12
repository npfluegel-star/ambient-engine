#!/usr/bin/env python3
"""Score the prompt router against hand-labeled REAL prompts.

The router replaced five hooks on 2026-07-29 and immediately showed a problem no unit test could:
on the user's actual typed prompts, `flower` fired 0 of 26 and `cub` fired 1 of 26 — and that one was a
false positive. The plumbing was fine; the JUDGMENT was untested, because every existing test asserted
behaviour on prompts written to exercise the code rather than prompts the user actually types.

This is the eval that makes a threshold change provable instead of vibes: change the classifier, run
this, and see whether it got BETTER — not merely different. Labels live in
`tests/data/route_labels.json` and are editable; they are Claude's reading of intent, not the user's.

    cd brain && uv run python scripts/eval_router.py
    cd brain && uv run python scripts/eval_router.py --errors     # only the misses

Exit code is 0 always — this is a measurement, not a gate. The gate is `tests/test_route_hook.py`,
which locks in the specific prompts that have already been argued about.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pathlib
import sys
from collections import Counter

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOK = ROOT.parent / "deploy" / "route-hook.py"
LABELS = ROOT / "tests" / "route_labels.json"
ROUTES = ("none", "plain", "heavy")


def load_hook():
    spec = importlib.util.spec_from_file_location("route_hook", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--errors", action="store_true", help="print only the misclassified prompts")
    ap.add_argument("--labels", default=None, help="path to a labels json (default: the tuning set)")
    ap.add_argument("--cwd", default=str(ROOT.parent), help="cwd the classifier should assume (a repo)")
    args = ap.parse_args()

    hook = load_hook()
    features, is_discussion, degraded = hook._classifier()
    if degraded:
        print("WARNING: running with the fallback classifier — `ambient` did not import. "
              "Results will not match the live hook, which runs under the brain venv.\n", file=sys.stderr)

    labels_path = pathlib.Path(args.labels) if args.labels else LABELS
    cases = json.loads(labels_path.read_text())["cases"]
    print(f"labels: {labels_path.name}\n")
    confusion: Counter = Counter()
    misses = []
    for c in cases:
        want, prompt = c["route"], c["prompt"]
        got, why = hook.classify(prompt, args.cwd, features, is_discussion)
        confusion[(want, got)] += 1
        if got != want:
            misses.append((want, got, why, prompt))

    total = len(cases)
    correct = sum(n for (w, g), n in confusion.items() if w == g)

    if not args.errors:
        print(f"router eval — {correct}/{total} correct ({correct / total:.0%})\n")
        width = max(len(r) for r in ROUTES) + 1
        print(" " * (width + 8) + "predicted")
        print(" " * (width + 2) + "".join(f"{r:>8}" for r in ROUTES))
        for want in ROUTES:
            row = "".join(f"{confusion[(want, got)]:>8}" for got in ROUTES)
            n = sum(confusion[(want, g)] for g in ROUTES)
            hit = confusion[(want, want)]
            rate = f"  {hit}/{n}" if n else ""
            print(f"want {want:<{width}}{row}{rate}")
        print()
        # Per-route recall is what actually matters here: the failure being fixed is that the
        # expensive routes never fired, which is a recall problem, invisible in overall accuracy.
        for r in ROUTES:
            n = sum(confusion[(r, g)] for g in ROUTES)
            if n:
                print(f"  {r:7} recall {confusion[(r, r)]}/{n}"
                      f"   precision {confusion[(r, r)]}/{sum(confusion[(w, r)] for w in ROUTES) or 1}")
        print()

    if misses:
        print(f"{len(misses)} miss(es):")
        for want, got, why, prompt in misses:
            print(f"  want {want:6} got {got:6} [{why}]  {prompt[:88]}")
    else:
        print("no misses.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
