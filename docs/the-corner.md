# The Corner — an AI-orchestration mastery coach

*Ambient pivot. Design doc. Status: detectors validated on real history; Ship 1 in progress.*

## Why (the reframe)

Ambient's proactive "catch" paradigm failed for a structural reason: a weak on-prem model
(7–14b) was asked to make a rung-5/6 judgment ("is this moment worth interrupting the user?")
under sparse feedback — low precision, mostly noise, unusable at the user's level. The substrate,
though, is excellent (6k+ events, 1,372 session transcripts, voice corpus).

So we stop asking a weak model to *judge the user's work* and start using cheap detectors to
*instrument how the user wields AI* — the one skill that is **domain-independent** and **compounds with
model progress** instead of being eaten by it.
Framing: *the user is the analyst for the AI; the AI is the manager.* Goal chosen: **skill-transfer,
not leverage** — the coach makes him *reach* for the higher-rung move, then **fades** as he
internalizes it, leaving permanent muscle. The time box is short, so value must land in **days**,
and a *dense* deployment (not a long one) is ideal for a tool whose whole job is to fade.

## The ladder we coach toward

1 prompt craft (strong) · 2 decomposition/fan-out · 3 verification · 4 context/tool orchestration ·
5 model/system intuition · **6 operator→architect** (the frontier). The ML-engineer gap lives at 4–6.

## Architecture (five parts)

1. **Observer** — parses Claude Code session `.jsonl` (`~/.claude/projects/**/*.jsonl`). Honest,
   structured signals: tool calls (`Agent`, `Bash`, `Edit`/`Write`, `ExitPlanMode`…), real user
   prompts, `permission-mode`, `isSidechain`. `ambient/corner/parse.py`.
2. **Detectors** — cheap, dumb, *true* signature-matchers; no model. `ambient/corner/detectors.py`.
   Each carries a **tier**: `live` (trusted mid-session) or `debrief` (session-end only, where a
   false positive is cheap).
3. **Playbook** — co-authored from frontier practice (rung-6 can't be mined from the user's data). Each
   entry: `signature → {rung, move, reach-prompt, reveal, internalization-test}`.
4. **Reach-engine** — per-technique state `unseen → exposed → reaching → internalized`, advanced ONLY
   by measured behavior. On `reaching` it **withholds** the move and poses the question; reveals only
   if stuck; goes quiet on `internalized`. This is "make me reach."
5. **Mirror** — directly-measured status, **no invented score**.

## Starter playbook — validated on 72 real interactive sessions (896 subagent transcripts excluded)

| Technique | Rung | Tier | Signature | Fires |
|---|---|---|---|---|
| verify-before-commit | 3 | **live** | committed code, 0 test runs the entire session | 2/72 |
| subagent-fan-out | 4 | **live** | ≥8 files edited, 0 `Agent` calls, no plan mode | 4/72 |
| build-an-eval | 5 | debrief | ≥2 behavior-bearing files changed, no eval artifact | 1/72 |
| stop-flogging-a-stuck-model | 5 | debrief | 3+ near-identical prompts in a row | 1/72 |
| right-model / right-effort | 5 | *deferred* | needs per-turn model metadata (fuzzy) | — |
| build-the-workflow | 6 | *deferred* | needs cross-session recurrence | — |

Silent on ~90% of sessions — the anti-catcher posture, proven on real data.

### What the backtest taught us (measure-don't-eyeball, applied to ourselves)
- **Subagents are `Agent`, not `Task`** in real transcripts — caught before a single detector ran.
- **Exclude `isSidechain` transcripts** — 896 of 968 sessions were spawned subagents, not the user.
- **Test-detection recall matters**: naive `pytest`-only detection produced 7 false positives
  (sessions that tested via `node --test`/custom harnesses). Broadening the signature took
  verify-before-commit from 78% false-positive to clean.
- **Test ≠ eval**: the user reliably runs tests (rung 3 ✓) but rarely builds evals (the rung-5/6 gap),
  so "measure" was split into its own stricter `build-an-eval` detector.

## Delivery — two ships (both this sprint)

- **Ship 1 — session-end debrief** (highest alpha first): a Claude Code **`Stop` hook**
  (`deploy/corner-debrief-hook.py`, wired beside the existing SessionStart/UserPromptSubmit hooks)
  reads the finished `.jsonl`, runs all detectors, advances reach-state, and delivers **one** reach
  (highest rung / confidence — never a pile-up). High-precision by construction (complete session).
- **Ship 2 — live coach** (fast-follow, trains behind): mid-build nudges for `live`-tier detectors
  only, without derailing the working session's context.

## Balance (the hardest problem) — earned & measured, not decreed

Precision is the real killer, not intrusiveness. We keep precision high *without* a slow ramp
because techniques are known frontier practice **and the shadow corpus already existed** (1,372
sessions) — so precision was measured in hours. Deployment is not gated on future grading. One
reach per session; one-keystroke kill + per-technique mute; every dismissal is training data.

## Invariants
- **Local, propose-only. No external writes without the user's approval.** The Corner only reads
  transcripts and writes its own local state (reach-engine) under Ambient's store.
- Build the Corner *using* the rung-4/6 technique it teaches; our build sessions are its first
  live corpus (dogfood).

## Layout
`brain/ambient/corner/`: `parse.py` · `detectors.py` · `backtest.py` (eval harness) ·
`reach.py` (state machine, Ship 1) · `debrief.py` (renderer, Ship 1). Store: `store/corner.py`.
Hook: `deploy/corner-debrief-hook.py`.
