---
description: Review the generative scout ideas — the "what if / another path / add-on / cleaner design" proposals that ranged out alongside your builds — and on your say-so per idea, route it to /plan. Ideas that already beat a measured gate are shown as auto-integrated.
---

You are surfacing the **scout pool** — the GENERATIVE half of the user's sub-agent fleet. While his builds ran, scouts
explored to the side asking "what if there's a better path, a high-leverage add-on, an adjacent problem worth taking,
or a cleaner design?" (the generative counterpart to the adversarial critic). Some ideas already **auto-integrated**
because they beat a measured gate; the rest wait for his verdict. **Nothing auto-builds from an un-integrated idea —
his verdict + his /plan approval are the gates.**

## Do this

1. Call **`scout_ideas(task)`** (or, with no specific task, review the open pool) — it returns the pool ranked by
   score, each with `kind`, `idea_text`, `rationale`, `testable_gain`, and `status`.
2. Show them as a tight, scannable list — one line each: `[<kind>] <idea_text>  · gain: <testable_gain>`. Lead with
   the highest-score. **Separate the `integrated` ones** (already folded in on a measured win — show the evidence)
   from the `proposed` ones awaiting his call.
3. For the proposed ideas, ask plainly per idea: **pursue it, park it, or no?** Be honest about which look like real
   alpha vs a scout reaching for something to say — don't oversell a tangent (he'll redline that).
4. On his verdict, call **`record_scout_verdict(signature, verdict, note)`** — `verdict` ∈ `pursue | park | no`,
   `note` = his reason (the reason is the strong signal, especially on `no` and `park`).
5. **On a `pursue`:** hand it to **`/plan <the idea — its testable_gain>`** — the orchestrator proposes the topology,
   he approves, it builds. (Only if he's ready now; otherwise `pursue` is recorded and he can `/plan` it later.)
6. Report: how many scouted, how many auto-integrated (with evidence), and what he pursued/parked.

## Rules
- **Generative ≠ noise.** A scout idea earns its place with a MEASURABLE `testable_gain`. If an idea has no way to
  verify its claim, flag it as speculative — don't dress a vague "could be nicer" as insight.
- **The gate is honest.** An `integrated` idea beat a real measured check (evidence attached). A `proposed` idea did
  not — present it as an option, not a fact.
- Capture every verdict (pursue AND park AND no with reasons) — that's how the scouts learn what's worth surfacing.
