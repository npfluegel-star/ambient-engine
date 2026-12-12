# METRIC PROVENANCE — inventory of every confident number in this repo

**Built 2026-07-29, branch `fix/stack-repair`.** This is an **inventory, not a fix**. Only the redline-gate
claim (row A) was corrected in this pass; everything else is listed so the next person knows what is load-
bearing and what is decoration.

Every claim gets exactly one verdict:

- **REPRODUCIBLE** — a harness exists and is named. Run the command, get the number (or a current one).
- **UNVERIFIABLE** — no harness found. The number cannot be regenerated from anything in this repo.
- **CONTRADICTED** — a harness exists and live data disagrees with the written claim. Both numbers given.

A note on "REPRODUCIBLE": several harnesses run against the **live DB or live transcript corpus**, so they
recompute the *metric* but not the *snapshot*. Those are marked **REPRODUCIBLE (drifts)** — you can re-derive
today's value, but you cannot reproduce the historical figure written in the doc. That distinction is the
whole point of this file.

---

## A. The redline gate — CONTRADICTED (corrected this pass)

| | |
| --- | --- |
| **Claimed** | `~0.43 recall / 0.47 precision`, "VALIDATED (2026-07-13, held-out n=150)", "3x a generic engineer" |
| **Actual** | `precision/recall as reported by `ambient redline-eval` (0.273/0.012 when first measured; it ACCRUES as the gate runs, so read the command, never this number)` (episodes 1769, gate_fired 22, interventions 492, tp 6, fp 16, fn 486) |
| **Harness** | `uv run ambient redline-eval` → `redline.gate_eval()`, `brain/ambient/engine/redline.py:50` |
| **Reproduced** | 2026-07-29, by me, output pasted below |

```json
{"episodes":1769,"gate_fired":22,"interventions":492,"tp":6,"fp":16,"fn":486,"precision":0.273,"recall":0.012}
```

**Why the old number is unverifiable.** It traces to commit `e61057a`, whose entire diff is 4 files
(`engine/redline.py`, `mcp/server.py`, `tests/test_redline.py`, `deploy/redline-gate-hook.py`) — **no eval
harness, no dataset, no held-out split**. `git log -S "0.43 recall" --all` returns only that commit. The
thing that produced the number was never committed, so it cannot reproduce. The doc restatements entered
later via `a113aee`, a docs-only commit.

**The caveat, stated but not used as a rescue.** The two figures measure different things: per `e61057a`'s
commit message the 0.43/0.47 was an **offline** test scored by an **independent judge**, while 0.012/0.273
is the **live self-check**, where `flagged` is set only when the session itself chose to surface a `⚠`. That
is a real asymmetry and it is why recall is so low. But it does not save the claim — recall 0.012 means the
gate surfaced a warning before **6 of 492** real interventions, and **precision 0.273**, the metric least
sensitive to the low fire rate, sits well under the advertised 0.47. Honest status: **unproven**.

**Sites corrected in this pass:**

| Location | Status |
| --- | --- |
| `brain/ambient/engine/redline.py:3-5` | FIXED |
| `deploy/redline-gate-hook.py:11` | FIXED |
| `docs/RESUME.md:20`, `:31` | FIXED |
| `docs/the-standard-manifesto.md:143`, `:259` | FIXED |
| `brain/ambient/mcp/server.py:939-940` (MCP tool desc) | **NOT APPLIED** — owned by another agent this session; exact patch in `HONESTY-server-py.patch.md`. This is the one served into live sessions, so it is the highest-priority remaining fix. |

---

## B. Prompt lifts `+18% / −15%` — CONTRADICTED (unfixed)

| | |
| --- | --- |
| **Location** | `deploy/claude-commands/plan.md:19` — "measured phrasing lifts (imperative +18%, naming a file lifts, questions −15%)" |
| **Harness** | `engine/prompts.py:measured_note()`, surfaced via the `best_prompts` / `improve_prompt` MCP tools |
| **Verdict** | **CONTRADICTED — by this repo's own source file** |

`brain/ambient/engine/prompts.py:147-151` documents that these exact numbers were **removed as falsified**:
against live data the lifts were `+0.21` and `−0.10`, and `names_target=True` measured a lift of **−0.01**
over n=3901 — i.e. the injected text asserted the opposite of what the same module computes. The source
comment ends "Never ship a number this function can contradict." The numbers were deleted from
`prompts.py` and **survive verbatim in `plan.md:19`**, which is a live slash-command surface.

**Recommended next fix after row A.** Same failure mode, same blast radius (injected into sessions).

---

## C. Bloom trigger `40%` blind / `50%` precise — REPRODUCIBLE

| | |
| --- | --- |
| **Location** | `brain/ambient/engine/flower_trigger.py:3`, `:7` |
| **Command** | `.venv/bin/python brain/scripts/eval_bloom_trigger.py` |
| **Dataset** | `brain/tests/fixtures_bloom_blind30.json` (30 frozen labeled items, `{none:5, bud:11, full:14}`), plus `fixtures_bloom_calibration.json` |

**The best-evidenced claim in the repo, and the model for the rest.** Frozen labeled fixture, balanced
accuracy, explicit always-bud/always-none stub floors, and the harness + fixture landed in the *same
commit* (`3d3c085`) as the claim. The docstring even points at the fixture as "the frozen evidence." This
is what a defensible number looks like here.

---

## D. Focus composite `−0.43 correlation` — REPRODUCIBLE

| | |
| --- | --- |
| **Location** | `brain/ambient/engine/daily_stats.py:213` |
| **Command** | `.venv/bin/python brain/scripts/eval_focus.py` (replays real scorecard history; exits non-zero on regression) |

Harness shipped in the same commit (`0b38e93`) as the claim. Also covered by `brain/tests/test_daily_stats.py`.
The metric is correctly **demoted** in-code rather than presented as a headline.

---

## E. Endorsement / taste AUCs — REPRODUCIBLE (drifts)

| Claim | Location |
| --- | --- |
| "raw held-out AUC (0.83) was a genre confound" | `brain/ambient/drive/endorse.py:17-18` |
| "a substring test on it scores AUC 0.98 with zero ML" | `brain/ambient/drive/endorse.py:124` |
| "a transparent `(kind,source)` baseline out-ranks the model (AUC ~0.957)" | `deploy/claude-commands/style-review.md:20` |

**Command:** `uv run ambient endorse-train` → `_gold_auc_ci()` / `_genre_baseline_auc()`
(`endorse.py:174-246`, stratified bootstrap, `_BOOT = 2000`).

**Caveat:** recomputes against whatever gold is in the **live DB**; there is no frozen gold snapshot, so
0.83 / 0.98 / 0.957 are not exactly reproducible. Credit where due — these are *self-falsifying* claims
(the module documents that its own model loses to a trivial baseline) and the model is correctly DORMANT.

**Related, unnumbered:** `brain/ambient/mcp/server.py:826,830` (`score_approach`) claims validation
"against his REAL grades (held-out ranking AUC)" with **no number attached**, while E3 says the model is
out-ranked by a trivial baseline and cannot earn promotion. Worth reconciling when server.py is next
touched.

---

## F. The Corner detectors — REPRODUCIBLE (drifts)

| Claim | Location |
| --- | --- |
| "validated on 72 real interactive sessions (896 subagent transcripts excluded)" + per-detector counts `2/72`, `4/72`, `1/72`, `1/72` | `docs/the-corner.md:41`, `:45-48` |
| "Silent on ~90% of sessions — proven on real data" | `docs/the-corner.md:52` |
| "896 of 968 sessions were spawned subagents"; "took verify-before-commit from 78% false-positive to clean" | `docs/the-corner.md:56-59` |
| "the shadow corpus already existed (1,372 sessions)" | `docs/the-corner.md:75-76` |

**Command:** `python -m ambient.corner.backtest [--projects DIR] [--samples N] [--min-lines N]`
(`brain/ambient/corner/backtest.py`, self-described as "This IS the eval harness"). Harness shipped in the
same commit (`ac4a64b`) as the claim.

**Caveat:** reads `~/.claude/projects/**/*.jsonl` **live**, so 72 / 896 / 968 / 1,372 drift and the
historical counts cannot be reproduced exactly. Re-run gives today's numbers, not these.

---

## G. Catch-trigger `11% precision` — UNVERIFIABLE (snapshot); metric REPRODUCIBLE

| | |
| --- | --- |
| **Location** | `brain/ambient/engine/triggers.py:3`; `docs/CATCH-REDESIGN.md:4`, `:11-12`, `:155` |
| **Claim** | "v1 had 24 triggers and ~11% precision (22 acted / 197 resolved)"; "~90% of what surfaced was garbage" |
| **Command** | `uv run ambient learn` → `engine/learn.py:precision()` (`learn.py:99-107`) |

The *metric* recomputes live per-trigger from the DB. The specific **22/197 v1 snapshot is gone** — the v1
triggers were deleted in the same commit (`49de20b`) that introduced the claim, and that commit added no
harness or dataset. The number is a historical epitaph; it can never be re-derived. Harmless as long as it
stays labeled "v1".

---

## H. Topology `n≈34, r≈0.15–0.30` — UNVERIFIABLE (honestly hedged)

| | |
| --- | --- |
| **Location** | `brain/ambient/engine/topology.py:9-10` |
| **Claim** | "the signal is real in direction… but WEAK and UNDERPOWERED (n≈34 sessions, r≈0.15–0.30, not significant)" |

`topology.py` computes partial correlations and sets an `underpowered` flag on live data
(`brain/tests/test_topology.py` covers the math), but there is **no CLI entry point** and the n≈34 probe is
not stored anywhere. **Not a problem in practice** — this is the one claim in the repo that states its own
weakness in the same breath. Model behavior for an unproven number.

---

## I. Fan-out gap `78%` — UNVERIFIABLE

| | |
| --- | --- |
| **Location** | `brain/ambient/drive/gap.py:5-6`; restated `docs/driving-style-roadmap.md:51-52` |
| **Claim** | "he endorsed fan-out but does it 78% of applicable sessions, so the missing 22% is where to nudge" |

Reads as illustrative, but the number is bare and gets restated in a roadmap as if measured. `gap.py`
computes gaps live from `style_grades` + detectors, but no harness produces "78%". Introducing commit
`c035ad4` added unit tests only, no dataset. **Fix: mark it as an example or delete the digits.**

---

## J. Judgment corpus `1,024 episodes` — REPRODUCIBLE (drifts), currently stale

| | |
| --- | --- |
| **Location** | `docs/RESUME.md:35` — "1,024 Claude-extracted episodes. Real." |
| **Check** | `uv run ambient distill-status` / `drive-extract` (it's a row count) |

**Already drifted:** `redline-eval` reports **1769** episodes as of 2026-07-29. A point-in-time snapshot
written as a standing fact, from docs-only commit `a113aee`. Low harm, but it is stale today.

---

## K. `ceiling-atlas.md` numbers — UNVERIFIABLE

| Claim | Location |
| --- | --- |
| "a thin CEILING (currently just 'fan out wider,' **gap 0.231**)" | `docs/ceiling-atlas.md:9` |
| "the user is already past **~95–97%** of the field"; "The gap to ~99.9%" | `docs/ceiling-atlas.md:16`, `:18` |

**No code anywhere computes a "gap 0.231"** — `git log -S "0.231"` returns only `76e146a`, a docs-only
commit with no harness and no dataset. The percentile claim is unmeasurable in principle (no defined
population, no instrument).

**Mitigating:** `docs/ceiling-atlas.md:65-67` is the repo's own honesty ledger and explicitly splits
"Proven anchors" from "**Asserted (high-signal, unproven)**". The fix is to move these two rows into the
Asserted column, not to delete them.

---

## L. Literature citations repeated as PROVEN / FIELD-TESTED — UNVERIFIABLE (by construction)

External results, not system-performance claims — but they carry confident framing and no citation
discipline, and several arrived in docs-only commits.

| Claim | Location |
| --- | --- |
| "tier-0 static… kills ~80% of a bold population" (AlphaEvolve) | `brain/ambient/engine/cascade.py:6` |
| "DGM/ADAS showed this works (SWE-bench 20→50%)" | `brain/ambient/engine/selfrewrite.py:5`; `docs/deeper-dream.md:29` |
| "PROVEN, 35× fewer rollouts, works from ~10 examples" | `docs/deeper-dream.md:33` |
| "65% vs 40% comprehension retention" | `docs/deeper-dream.md:84` |
| "PROVEN — 285 iterations, 1,094 merged PRs, zero regressions" | `docs/deeper-dream.md:93` |
| "self-preference inflates own outputs ~10%; position bias flips 10–30% of pairwise verdicts" | `docs/ceiling-atlas.md:31-32`; `docs/six-laws-spec.md:28` |

⚠️ **`docs/deeper-dream.md:93` cites "arXiv 2603.25697"** — a **future-dated / implausible identifier**.
Verify that paper exists before this number is repeated anywhere else.

These are fine to keep *if* relabeled as external citations rather than "PROVEN" — the word implies
in-repo evidence that does not exist here.

---

## M. Metric definitions with no claimed values — NOT CLAIMS (listed for completeness)

No verdict needed; these define metrics rather than assert results.

- `brain/ambient/engine/checkpoint.py:167,181-182` and `brain/ambient/store/checkpoint_ledger.py:122-123` —
  `escalation_precision` / `escalation_recall` / `over_escalation_rate` / `miss_rate`, computed live.
- `brain/ambient/engine/gepa.py:9-10,15-20` — "agreement rate on held-out is the eval", explicitly
  self-limited at :15-20 ("a SCREEN, not a proof… Corroboration, not certification"). No number claimed.
  **This is the right way to write an unproven claim.**

---

## Summary

| # | Claim cluster | Verdict | Command |
| --- | --- | --- | --- |
| A | Redline gate 43%/47%/3x | **CONTRADICTED** (0.273 / 0.012) | `uv run ambient redline-eval` |
| B | Prompt lifts +18% / −15% | **CONTRADICTED** (+0.21 / −0.10 / −0.01) | `improve_prompt` MCP |
| C | Bloom trigger 40% / 50% | REPRODUCIBLE (frozen fixture) | `brain/scripts/eval_bloom_trigger.py` |
| D | Focus −0.43 correlation | REPRODUCIBLE | `brain/scripts/eval_focus.py` |
| E | Endorsement AUCs 0.83 / 0.98 / 0.957 | REPRODUCIBLE (drifts) | `uv run ambient endorse-train` |
| F | Corner 72-session backtest | REPRODUCIBLE (drifts) | `python -m ambient.corner.backtest` |
| G | Catch 11% precision (v1) | UNVERIFIABLE (snapshot) | metric only: `uv run ambient learn` |
| H | Topology n≈34, r≈0.15–0.30 | UNVERIFIABLE (hedged in text) | — |
| I | Fan-out gap 78% | UNVERIFIABLE | — |
| J | Corpus "1,024 episodes" | REPRODUCIBLE (drifts) — now **1769** | `uv run ambient distill-status` |
| K | ceiling-atlas 0.231, 95–97% | UNVERIFIABLE (docs-only commit) | — |
| L | deeper-dream literature numbers | UNVERIFIABLE (external, one bad arXiv id) | — |

**Two rows are actively misleading and both are injected into live sessions:** **A** (fixed here except
`server.py` — see `HONESTY-server-py.patch.md`) and **B** (`plan.md:19`, unfixed, and contradicted by this
repo's own source comment).

**The pattern worth naming:** every claim that survives scrutiny (C, D) shipped its harness *in the same
commit* as the number. Every claim that failed (A, K, L) arrived in a commit with no harness — usually a
docs-only one. That is the cheap test to apply going forward: **if the commit that adds a number does not
add the thing that produced it, the number is decoration.**
