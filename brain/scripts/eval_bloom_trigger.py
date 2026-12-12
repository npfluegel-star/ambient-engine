#!/usr/bin/env python3
"""Eval: does reading THREAD CONTEXT let the bloom trigger read the user's real asks — where text-only couldn't?

The per-prompt text sensor (engine.substance) scored 40% (balanced) on the user's real asks BLIND (labels given cold,
shown only the ask — tests/fixtures_bloom_blind30.json), near chance, because his asks are terse pointers ("run a new
batch", "continue", "send it") whose substance is in the thread, not the sentence. The daemon trigger
(engine.flower_trigger) reads the preceding context with a model. This eval measures whether that actually helps —
HONESTLY, with a metric a degenerate stub cannot game.

WHY BALANCED ACCURACY + EXPLICIT STUBS (a cub-critic caught the earlier version):
The blind-30 is class-imbalanced — {none:5, bud:11, full:14}, so 25/30 are "bloom". A naive "bloom-decision" floor
below the 25 majority base-rate is passed by an ALWAYS-BUD stub that reads no context at all (25/30 not-none "correct",
0 none<->full pairs). So this eval instead uses BALANCED ACCURACY (mean of per-class recall — immune to the majority
class) and REQUIRES the real trigger to beat the always-bud AND always-none stubs computed right here. It also reports
the two asymmetric error rates that actually matter:
  * false-bloom  = a `none` ask that got bud/full — a swarm fired (tokens, no veto) on something non-substantive.
  * missed-bloom = a `full` ask that got none — real substantive work the flower slept through.

TWO SEPARATE VERDICTS (they are not the same question):
  1. "context beats text-only" — did the build do its job? Gated on balanced accuracy > text-only and > both stubs.
  2. "ready to WIRE" — safe to auto-fire with no human confirm? Gated on none-recall (false-bloom suppression). The
     current trigger PASSES (1) but FAILS (2): it over-blooms (none-recall ~20%). That's the honest state — a real
     improvement, not yet wireable. Fixing the over-bloom is prompt work to validate on a FRESH blind pull, NOT by
     fitting these 30 (a SEEN set now).

Needs a live Ollama (the daemon's model) — NOT a pytest (the suite is hermetic by design).
Run:  .venv/bin/python scripts/eval_bloom_trigger.py
Exits non-zero if verdict (1) regresses — i.e. if context-reading stops beating text-only / the stubs.
"""
from __future__ import annotations

import json
import pathlib
import sys

from ambient.engine import flower_trigger, substance
from ambient.llm import ollama_client

_FIXTURES = pathlib.Path(__file__).resolve().parent.parent / "tests" / "fixtures_bloom_blind30.json"
_SIZES = [flower_trigger.NONE, flower_trigger.BUD, flower_trigger.FULL]

BAL_MARGIN = 0.03      # trigger must beat text-only balanced-acc by at least this (measured gap ~0.11)
WIRE_NONE_RECALL = 0.60   # to auto-fire with no veto, must correctly SUPPRESS >=60% of non-substantive asks


def _score(fx, calls: dict) -> dict:
    per = {c: [0, 0] for c in _SIZES}     # size -> [correct, total]
    false_bloom = missed_bloom = 0
    for x in fx:
        lab, got = x["label"], calls[x["n"]]
        per[lab][1] += 1
        per[lab][0] += got == lab
        if lab == flower_trigger.NONE and got != flower_trigger.NONE:
            false_bloom += 1
        if lab == flower_trigger.FULL and got == flower_trigger.NONE:
            missed_bloom += 1
    rec = {c: (per[c][0] / per[c][1] if per[c][1] else 0.0) for c in _SIZES}
    return {"recall": rec, "bal": sum(rec.values()) / 3, "false_bloom": false_bloom, "missed_bloom": missed_bloom,
            "none_total": per[flower_trigger.NONE][1], "full_total": per[flower_trigger.FULL][1]}


def main() -> int:
    if not ollama_client.available():
        print("Ollama is down — this eval needs the daemon's model. Start Ollama and retry.", file=sys.stderr)
        return 2
    fx = json.loads(_FIXTURES.read_text())

    text = _score(fx, {x["n"]: substance.size(x["ask"])["size"] for x in fx})
    trig = _score(fx, {x["n"]: flower_trigger.should_bloom(
        x["ask"], x["prior_action"] or "", x["situation"] or "", tier="small")["size"] for x in fx})
    # degenerate stubs the eval MUST reject (the critic's attack, made explicit)
    stub_bud = _score(fx, {x["n"]: flower_trigger.BUD for x in fx})
    stub_none = _score(fx, {x["n"]: flower_trigger.NONE for x in fx})

    def line(name, s):
        r = s["recall"]
        print(f"{name:22} bal-acc {s['bal']:.0%} | none-recall {r['none']:.0%} "
              f"({int(round(r['none']*s['none_total']))}/{s['none_total']}) bud {r['bud']:.0%} full {r['full']:.0%}"
              f" | false-blooms {s['false_bloom']}/{s['none_total']} missed {s['missed_bloom']}/{s['full_total']}")
    line("ALWAYS-BUD (stub)", stub_bud)
    line("ALWAYS-NONE (stub)", stub_none)
    line("TEXT-ONLY (no ctx)", text)
    line("DAEMON TRIGGER", trig)

    # --- VERDICT 1: context beats text-only, and isn't a degenerate stub ---
    ok = True
    if trig["bal"] < text["bal"] + BAL_MARGIN:
        print(f"\nFAIL: trigger bal-acc {trig['bal']:.0%} does not beat text-only {text['bal']:.0%} by {BAL_MARGIN:.0%}.")
        ok = False
    if trig["bal"] <= max(stub_bud["bal"], stub_none["bal"]):
        print(f"\nFAIL: trigger bal-acc {trig['bal']:.0%} no better than a degenerate stub "
              f"({max(stub_bud['bal'], stub_none['bal']):.0%}).")
        ok = False
    print("\nVERDICT 1 (context beats text-only): " + ("PASS" if ok else "REGRESSION"))

    # --- VERDICT 2: ready to WIRE (auto-fire, no veto) — reported, not part of the exit code ---
    wireable = trig["recall"][flower_trigger.NONE] >= WIRE_NONE_RECALL
    print(f"VERDICT 2 (ready to wire, none-recall >= {WIRE_NONE_RECALL:.0%}): "
          + (f"PASS" if wireable else
             f"NOT YET — none-recall {trig['recall'][flower_trigger.NONE]:.0%} < {WIRE_NONE_RECALL:.0%} "
             f"(over-blooms {trig['false_bloom']}/{trig['none_total']} non-substantive asks). "
             f"Prompt work, validate on a FRESH blind pull."))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
