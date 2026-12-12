#!/usr/bin/env python3
"""Eval: does the day-scorecard measure real output, or just punish long days?

The old `focus_score` was a ratio — deepwork / active — computed over PER-CATEGORY
blocks. Because a long day interleaves building/dealflow/research, it shattered into
sub-15-minute blocks that scored as zero deep work. The score therefore FELL as real
output ROSE. This eval replays the real scorecard history and asserts that the
reported numbers now track output instead of inverting it.

Run:  .venv/bin/python scripts/eval_focus.py
Exits non-zero if the metric regresses to punishing long days.
"""
from __future__ import annotations

import statistics
import sys

from ambient.engine import meetings as mtg
from ambient.engine.daily_stats import (
    DEEPWORK_MIN, _bounds, _focus_blocks, _work_stretches, engaged_intervals,
)
from ambient.store import db

HEAVY_MIN = 400   # a long working day
LIGHT_MAX = 250   # a short one
# A day is only evidence about deep work if there was a day to speak of. Below this,
# reporting zero deep work is CORRECT, not a defect — today-so-far (10 active min at
# 00:20) must not read as "a full working day reports zero deep work".
MIN_DAY = 60


def runs_for(conn, date: str) -> list[list]:
    lo, hi = _bounds(date)
    try:
        windows = mtg.meeting_windows(conn, lo, hi)
    except Exception:
        windows = []
    runs: list[list] = []
    for _app, _ent, cat, mins in engaged_intervals(conn, lo, hi, windows):
        if runs and runs[-1][0] == cat:
            runs[-1][1] += mins
        else:
            runs.append([cat, mins])
    return runs


def old_score(runs: list[list]) -> tuple[float, float]:
    """The retired composite, for comparison only."""
    active = sum(m for _, m in runs)
    blocks = _focus_blocks(runs)
    deep = sum(m for c, m in blocks if c != "meetings" and m >= DEEPWORK_MIN)
    return active, (round(100 * deep / active) if active else 0)


def new_facts(runs: list[list]) -> dict:
    stretches = _work_stretches(runs)
    deep = [s for s in stretches
            if s["label"] == "work" and s["minutes"] >= DEEPWORK_MIN]
    longest = max((s["minutes"] for s in deep), default=0)
    chain = [s["label"] for s in stretches if s["label"] != "meetings"]
    thrash = sum(1 for a, b, c in zip(chain, chain[1:], chain[2:])
                 if a == "work" and b == "personal" and c == "work")
    return {"deepwork": sum(s["minutes"] for s in deep),
            "sessions": len(deep), "longest": longest, "thrash": thrash,
            # The one-line baseline the stretch machinery has to beat to exist.
            "naive": sum(m for c, m in runs if c not in ("personal", "meetings"))}


def _r2(xs: list[float], ys: list[float]) -> float:
    """Share of ys explained by xs. 1.0 = ys is just a restatement of xs."""
    if len(set(ys)) < 2 or len(set(xs)) < 2:
        return 1.0
    return statistics.correlation(xs, ys) ** 2


def main() -> int:
    conn = db.connect()
    dates = [r[0] for r in conn.execute(
        "SELECT date FROM daily_stats WHERE active_minutes > 0 ORDER BY date")]
    if len(dates) < 5:
        print(f"SKIP: only {len(dates)} days of history; need >= 5 to evaluate.")
        return 0

    rows, skipped = [], 0
    for d in dates:
        runs = runs_for(conn, d)
        active, old = old_score(runs)
        if active < MIN_DAY:
            skipped += active > 0
            continue
        rows.append({"date": d, "active": active, "old": old, **new_facts(runs)})
    if skipped:
        print(f"({skipped} day(s) under {MIN_DAY} active min excluded — too small to "
              f"say anything about deep work)")
    if len(rows) < 5:
        print(f"SKIP: only {len(rows)} substantial days; need >= 5 to evaluate.")
        return 0

    act = [r["active"] for r in rows]
    old = [r["old"] for r in rows]
    deep = [r["deepwork"] for r in rows]

    corr_old = statistics.correlation(act, old)
    corr_new = statistics.correlation(act, deep)

    heavy = [r for r in rows if r["active"] >= HEAVY_MIN]
    light = [r for r in rows if r["active"] <= LIGHT_MAX]

    print(f"{len(rows)} days of real history\n")
    print(f"{'date':12}{'active':>8}{'OLD focus':>11}{'deepwork':>10}"
          f"{'sessions':>10}{'longest':>9}{'thrash':>8}")
    for r in rows:
        print(f"{r['date']:12}{r['active']:8.0f}{r['old']:11.0f}"
              f"{r['deepwork']:10.0f}{r['sessions']:10}{r['longest']:9.0f}"
              f"{r['thrash']:8}")

    print("\nDoes the metric track real output, or invert it?")
    print(f"  corr(active, OLD focus_score) = {corr_old:+.3f}   (negative = punishes work)")
    print(f"  corr(active, deepwork_minutes) = {corr_new:+.3f}")

    failures = []
    if corr_old >= 0:
        print("\nNOTE: old score is not inverted on this history; nothing to prove.")
    if corr_new < 0.5:
        failures.append(
            f"deepwork_minutes should rise with a longer day (want corr >= 0.5, "
            f"got {corr_new:+.3f})")

    # --- Can this eval fail? ---
    # An oracle its author cannot fail proves nothing. A NULL metric that just
    # restates active_minutes scores corr = +1.000 here, BEATING the real metric's
    # +0.94 -- so non-inversion is necessary, never sufficient. The fields have to
    # earn their place by carrying signal active_minutes does NOT already carry.
    null_corr = _r2(act, act) ** 0.5
    print(f"\nCan this eval fail? NULL metric (deepwork := active_minutes) "
          f"scores corr {null_corr:+.3f} on the check above — it PASSES, and beats "
          f"the real {corr_new:+.3f}. So that check alone proves nothing.")

    naive = [r["naive"] for r in rows]
    r2_naive = _r2(naive, deep)
    print(f"\nDoes the stretch machinery earn its keep?")
    print(f"  deepwork_minutes vs one-line (active - personal - meetings): "
          f"R2 = {r2_naive:.4f}")
    delta = statistics.mean(abs(d - n) for d, n in zip(deep, naive))
    print(f"    mean |difference| = {delta:.1f} min on a {statistics.mean(deep):.0f} "
          f"min mean day  ->  deepwork_minutes is ~a rename of 'work minutes' here.")

    # These two are the fields that must NOT be restatements of active_minutes.
    r2_longest = _r2(act, [r["longest"] for r in rows])
    thrash_vals = [r["thrash"] for r in rows]
    r2_thrash = _r2(act, thrash_vals)
    print(f"  longest_block_minutes vs active: R2 = {r2_longest:.3f} "
          f"({100 * (1 - r2_longest):.0f}% independent signal)")
    print(f"  thrash_count vs active:          R2 = {r2_thrash:.3f} "
          f"({100 * (1 - r2_thrash):.0f}% independent signal); "
          f"nonzero on {sum(1 for t in thrash_vals if t)}/{len(thrash_vals)} days")

    if r2_longest > 0.9:
        failures.append(
            f"longest_block_minutes is a restatement of active_minutes "
            f"(R2 {r2_longest:.3f}) — it adds nothing")
    if len(set(thrash_vals)) < 2:
        failures.append(
            f"thrash_count is degenerate (always {thrash_vals[0]}) — a field that "
            f"never varies cannot inform anything")

    if heavy and light:
        h = statistics.mean(r["deepwork"] for r in heavy)
        ll = statistics.mean(r["deepwork"] for r in light)
        ho = statistics.mean(r["old"] for r in heavy)
        lo_ = statistics.mean(r["old"] for r in light)
        print(f"\n  heavy days (>={HEAVY_MIN}m, n={len(heavy)}): "
              f"OLD focus {ho:.0f} | deepwork {h:.0f}m")
        print(f"  light days (<={LIGHT_MAX}m, n={len(light)}): "
              f"OLD focus {lo_:.0f} | deepwork {ll:.0f}m")
        if ho >= lo_:
            print("  NOTE: old score did not rank light days above heavy here.")
        if h <= ll:
            failures.append(
                f"heavy days must show more deep work than light days "
                f"(heavy {h:.0f}m vs light {ll:.0f}m)")

    # The fix's whole premise: work→work switching must not shred a real working day.
    worst = min(rows, key=lambda r: r["old"])
    print(f"\n  worst OLD day ({worst['date']}, focus {worst['old']}): "
          f"now reads {worst['deepwork']:.0f}m deep work across "
          f"{worst['sessions']} session(s), longest {worst['longest']:.0f}m, "
          f"thrash {worst['thrash']}")
    if worst["deepwork"] <= 0:
        failures.append(f"{worst['date']}: a full working day "
                        f"({worst['active']:.0f} active min) reports zero deep work")

    if failures:
        print("\nFAIL:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("\nPASS: the scorecard tracks output instead of inverting it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
