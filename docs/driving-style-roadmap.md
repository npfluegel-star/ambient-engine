# Driving-Style Capture — Phase 3 roadmap ("the next level")

Exploratory synthesis (2026-07-10). Phases 1–2 are built + live; this maps what's next.
**Nothing here is built yet** — it's the direction, to build incrementally.

## The framing

The scarce resource is the user's grades (25 verdicts so far). The learner is a small classifier on the
candidate's evidence-feature vector — it needs *few* labels, so the lever is **label-efficiency +
free labels**, not model size. Two observations that collapse "eight ideas" into one coherent phase:

- The four **training-speedup levers compose into one workstream**: a label data-program feeding a
  small reward model.
- The four **data-uses are applications** that sit on top of a trained model + accumulated styles.

Everything reuses existing infra: `store/styles.py`, `engine/learn.py::export_training` (already emits
`kind:"style"`), `engine/twineval.py` (eval-gate pattern), `corner/outcomes.py`, and the
`cub-eval`/`cub-optimize`/`cub-selfplay` discipline (gold is human-only; eval-gated; calibrated).

## Phase 3a — the label data-program (the cheap unlock)

Makes the reward model trainable *now* instead of waiting months for hand-grades. A `drive/labels.py`
assembles a weighted, provenance-tagged labeled set from four sources:

| Source | Label | Weight | How |
|---|---|---|---|
| Human gold (`style_grades`) | accept/reject | 1.0 | already have 25; the ONLY thing in the eval set — never contaminated by weak labels |
| Harvested implicit accepts | accept | high | cross-reference mined candidates vs existing memory `feedback-*.md` + profile Operating Principles; a match = a free accept |
| Weak-supervision labeling functions | accept/reject | <1.0 | source priors (`usual_behavior`→reject, `detector`+high-consistency→accept), overlap-with-memory→accept; combine via `styles.accept_rates` |
| Passive signals | accept / weak-reject | varies | promotion=accept; long-unreviewed=weak-reject; consistency as a continuous weak-label/feature |

Extend `export_training` to emit these tagged with provenance + confidence. Net: ~25 → a few hundred
labels with **zero extra review time**.

## Phase 3b — the reward model + active learning

`drive/reward.py`: a small **calibrated** classifier (logistic / GBM) on the evidence features →
predicted accept-probability.
- **Gold-only held-out eval** (ECE/Brier + agreement vs the user's actual verdicts), eval-gated
  `is_promoted` mirroring `twineval` — the learned order runs only when it beats the raw measured sort.
- **Non-autonomous by construction**: it only REORDERS the `/style-review` queue; `grade_style` stays
  the sole path to accepted. High rank = corroboration; the user's grade = certification.
- **Active learning**: surface the uncertain (predicted ≈ 0.5) / source-disagreement candidates first
  (the `rank.py` seam) so each review teaches the most.
- **Synthetic near-misses** (cub-selfplay): perturb accepted/rejected styles to fatten the decision
  boundary — a **regularizer only, never gold** (ground-in-data guardrail).

## Phase 3c — applications (each a small add; pick order later)

- **Corner closure** *(highest leverage)* — report the gap between a style the user *endorses* and his
  *actual* per-session consistency; the gap = coaching targets (e.g. fan-out endorsed but done 78% →
  coach the missing 22%). Corner detects misses, this detects styles — two halves of one mirror.
  Reuses `corner/outcomes.py` + accepted styles.
- **Self-mirror** — consistency-over-time trends: is the user internalizing techniques? The Corner's
  north star (skill acquisition), quantified.
- **Portable operating-profile** — `my_styles()` → a "drive like the user" system-prompt preamble usable
  by ANY agent, not just Claude memory.
- **Style-conformance judge** — expose the reward model as an "is this how the user works?" scorer for AI
  outputs (did it build an eval? did it fan out?). A style-grounded verifier; connects to Keel/Quorum.

## Sequencing

Push (done) → **3a** (cheap, unlocks everything) → **3b** (train + calibrate) → first **3c** app
(Corner closure is the natural one). Each step is small and independently shippable — no big-bang build.
