# Next-Drive — the re-spec that makes "the user as objective function" possible now

## The goal
When a Claude Code session finishes a turn, it recommends the user's likely next step and asks for a
yes/no. As it improves, it starts completing that "next drive" unattended — reaching for the moves the
user would.

Two prizes, one loop: **less time in the loop** (it drives; you confirm, then it drives unattended) and
**better time in the loop** (it reaches for the higher-rung moves you endorse but under-execute).

## Why the prior spec kept hitting "not possible" — and why that was wrong
The prior frontier spec (F1 revealed reward → F2 self-play → F3 learner → plan-scorer) treated the dream
as a set of **trained scalar models** gated on a **hand-graded corpus that accrues slowly**. Every model
sat dormant. I blamed data scarcity. That was the error:

- **The judgment corpus already exists in full** — 1,776 transcripts, thousands of real decision points
  where the user corrected / redlined / rebuilt / reframed / accepted, each with the actual before/after and
  his exact words. That is the richest possible record of how he thinks.
- **The two real blockers were self-inflicted:** (1) *bad extraction* — the miner reduced that corpus to
  57 regex-labeled raw prompts with placeholder context; (2) *wrong form* — compressing rich, contextual,
  high-dimensional judgment into a trained scalar on 8 features fit on a tiny gold set.

Fix both and the dream is buildable now. **The frontier LLM is the judgment engine; the transcript
history is the corpus; retrieval is the mechanism.** (This is the user's own proven thesis: data + retrieval
> the weak fine-tune.)

## The loop
```
turn ends ──▶ PREDICT next drive ──▶ surface [yes / no / edit] ──▶ the user confirms
   ▲              (retrieval-grounded)                                    │
   │                                                                      ▼
   └──────── GRADUATE autonomy ◀── track yes-rate per class ◀── LEARN (predicted vs actual = gold)
             (auto-drive the classes it has earned, low-stakes first, undoable)
```
One act — the user's yes/no/edit — is simultaneously the **product** (he just says yes), the **gold**
(predicted vs. his actual next move), and the **metric** (yes-rate = accuracy). There is never a separate
grading step. This is what dissolves the gold bottleneck that killed the prior spec.

## v1 prediction target (the user's call): structured action + drafted prompt
Predict the next-action CLASS **and** draft the concrete prompt for it:
`{action_class ∈ [continue, correct, commit, reproduce, review, fan_out, next_subtask, redline,
rebuild, pivot, verify, approve, ...], drafted_prompt, confidence, grounding}`.
Tractable now, measurable *per class* (we see exactly which drives it nails), and the natural on-ramp to
autonomy (auto-execute the classes whose yes-rate has earned it). Free-form verbatim prediction is the
later ambition; structured-first is how we get a rising yes-rate we can act on.

## Architecture (three stages, each independently valuable)

### Stage 1 — Rich corpus + the OFFLINE proof (build first; prove before surfacing)
- **`judgment/extract.py`** — a batch LLM pass over the transcript history. At each decision point (a the user
  prompt following an assistant turn), extract a grounded episode into a new **`drive_episodes`** table:
  `{session_id, ts, situation (what the AI had just done), prior_state, user_action (verbatim), action_class,
  principle (inferred — flagged as inference), embedding}`. Ground every episode in the user's verbatim words +
  the real prior turn; separate FACT from INFERENCE. Reuses `enrich/claude_code.py` (already walks turns +
  tool calls) + `engine/semantic.py` (embeddings). Cheap model (local twin / Haiku) or the session; batched.
- **The proof (the user's exact metric, self-supervised, zero hand-grading):** hold out decision points; hide
  `user_action`; retrieve similar episodes; have the grounded LLM predict `action_class` + a drafted prompt;
  compare to what the user ACTUALLY did next. **Baseline = plain Claude with no retrieval.** Success =
  grounded beats baseline on held-out next-action-class accuracy (and this proves it models *the user*, not
  generic-next-step — the F1/Quorum guard). Report the number before anything goes live.

### Stage 2 — Live suggest loop
- **Stop hook** (`deploy/next-drive-hook.py`, Stop event) → MCP **`predict_next_drive(session)`** →
  retrieval-grounded prediction → surfaced as `Next: <drafted_prompt> [yes / no / edit]`.
- Log predicted-vs-actual + the user's verdict to **`drive_predictions`** (the live gold, = the offline eval
  running continuously). Yes-rate per `action_class` accrues.
- The "reaches like me" upgrade: when the drive is an orchestration move, route through the existing
  `/plan` grounding (`engine/orchestrate.py`) so the drafted prompt is the frontier-scale version.

### Stage 3 — Graduated autonomy (earned, not assumed)
- Per `action_class`, when yes-rate ≥ threshold AND N ≥ min AND the class is low-stakes, the class
  **graduates**: the system executes the predicted next drive itself (with undo + escalation on low
  confidence) instead of asking. The user stays in the loop only for non-graduated / high-stakes / flagged-
  uncertain drives. Reuses the existing autonomy ledger + rungs (`autonomy_log`, `autonomy_status/undo`)
  and `engine/learn.py`'s bounded outcome→policy graduation.

## Honest risks + mitigations (so "possible" is credible)
- **Extraction confabulation.** An LLM extracting "what the user meant" can invent. → Ground every episode in
  verbatim + real prior turn; mark inference as inference; the user validates the EXTRACTOR on a sample once
  (measure precision), not every row.
- **Free-form prediction is hard.** → v1 predicts the structured class + a draft; measured per class;
  "yes-after-a-small-edit" counts; expand from the predictable classes outward.
- **Autonomy is real action.** → Suggest-only until the measured yes-rate earns each class; low-stakes
  first; always undoable; existing rung discipline.
- **Is it the user or generic-Claude?** → The offline "beat plain Claude at predicting *the user*" test is the
  standing guard; re-run as the corpus grows.
- **Extraction cost.** → Batch, cheap model, sample/chunk the 1,776 transcripts; incremental thereafter.

## Reuse map (not a rebuild)
- `enrich/claude_code.py` (turn/tool walk), `engine/semantic.py` (embeddings/retrieval),
  `engine/orchestrate.py` + `/plan` (the frontier "reaches like me" drive), `engine/learn.py` (yes-rate →
  graduation), `autonomy_log` + `autonomy_status/undo` (the autonomy substrate), the Stop-hook pattern
  (`deploy/*-hook.py`), `store/judgments.py` (the Track-A structured-capture discipline).
- Net-new: `judgment/extract.py`, `drive/predict.py`, `store/drive_episodes` + `drive_predictions`,
  MCP `predict_next_drive`, `deploy/next-drive-hook.py`.

## Success criterion (the whole thing is built around this)
Grounded next-drive prediction beats plain Claude at predicting the user's ACTUAL next move on held-out
transcript decision points (offline) → rising live yes-rate (Stage 2) → per-class autonomy graduation
(Stage 3). Provable from data that already exists; no hand-grading bottleneck.
