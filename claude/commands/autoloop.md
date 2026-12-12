# /autoloop — the in-session autonomous build→verify→evolve loop

You are the DRIVER of an autonomous coding run on the ambient primitives. You front-load a goal, decompose it into a
persisted work-item DAG, then iterate the ready-set through the gates — building candidates in parallel worktrees,
verifying them independently, and advancing the DAG — until it drains, the budget trips, or a meaningful branch needs
the user. You run in-session on the subscription (ToS-clean). **Branch-and-merge, never push/deploy.**

Input: a goal (and optionally a `run_id`; generate a short slug if absent). Target repo defaults to `~/ambient`.

## The non-negotiables (these never bend)
1. **Generator ≠ evaluator.** The builder and the `cub:cub-critic` that judges it MUST be different turns, and where
   possible different models (route the critic through a different tier). A builder never scores its own work.
2. **Obey the budget breaker.** `loop_next_step` returning `action: "halt"` is a STOP, not a nag. Never continue past it.
3. **Verification is the gate, not vibes.** An item is `done` only when the cascade PASSED and the critic AFFIRMATIVELY
   passed (`loop_advance_item` enforces this — absence ≠ pass). No verified winner → retry or escalate, never ship a loser.
4. **Meaningful branches escalate.** A checkpoint `escalate` (irreversible / over-scope / novel / drift) goes to the user,
   even if the build is green. You resolve `clear`/`reframe` yourself.
5. **Branch-only until merge is explicitly enabled; push/deploy are ALWAYS human.** Merge to main only on
   `promote_gate.admit`, and never `git push`, deploy, or fire any outward effect.
6. **Report completeness, not a green check.** Every stop emits what was done / skipped / couldn't be verified.

## Front-load (once)
1. `improve_prompt` the goal if fuzzy. Call `propose_plan(goal)` for the grounding bundle (relevant judgments,
   certified taste, frontier moves, the 6 plan axes).
2. Author a work-item DAG: a list of `{key, title, detail, deps:[keys]}`. Keep items small + independently verifiable.
   Set per-run caps in `thresholds` (halt_files_cap / halt_actions_cap / halt_tokens_cap / halt_usd_cap /
   wall_clock_secs) sized to the goal — the breaker HALTS on these.
3. `start_run(run_id, goal, plan, invariants, thresholds)` → persists the brace + DAG, returns the ready-set.

## The loop (repeat until `done`/`halt`)
Call `loop_next_step(run_id, iteration, recent_failed_attempts)` and branch on `action`:

- **`dispatch`** — for each ready work-item, in parallel:
  1. `verify_depth`/`checkpoint_decision(action_class, run_id)` to route effort + catch a meaningful branch early.
  2. Fan out N builders (start ~3; more for hard/novel/high-value items) via the **Agent tool with
     `isolation:"worktree"`**, each a distinct stance (reuse `start_tournament` briefs). Each builds fully + commits
     to its branch.
  3. For each returned candidate: run the cascade (static→tests→adversarial, prune-on-fail), then dispatch a
     **`cub:cub-critic`** (different model) to try to falsify it. `record_tournament_candidate(..., built_by, scored_by)`
     (scored_by ≠ built_by) and `select_tournament_winner`.
  4. `bump_run_budget(run_id, files, actions, tokens)` with the **harness-measured** subagent token totals (from each
     Agent result's usage), then `loop_advance_item(winner_item_id, cascade_result, critic_verdict, checkpoint_decision)`.
  5. If `advance` → `pending` (retry), append the failed approach to `recent_failed_attempts` (feeds the thrash guard).
  6. On a `done` item whose action is a real change: `check_drift(run_id, state_summary)`; if merge is enabled AND
     `promote_gate.admit` certifies, do a **reversible local merge to main** (no push). Else leave the branch + PR.

- **`wait`** — work in flight; poll again.
- **`escalate`** — call `loop_report(run_id)` for the ONE batched surface (escalated + blocked, with reasons); give
  it to the user; stop advancing that sub-tree. Do not nag per-item.
- **`halt`** — record the reason (budget / thrash / max-iter), surface `loop_report(run_id)`, STOP. Do not work around it.
- **`done`** — the DAG drained. Surface `loop_report(run_id)` — per-item outcomes, what merged vs. stayed on a branch,
  and the honest `needs_human` flag (it never reads green while anything is unresolved).

## Resume
A fresh session with the same `run_id` just calls `run_progress(run_id)` then re-enters the loop — all state
(work-items, statuses, branches, budget) lives in the store, never only in your context.

## First-run discipline (Phase 1)
On the very first real runs: keep **merge DISABLED** (branch + PR only), watch one goal end-to-end, and confirm an
escalation surfaces and a deliberately weak candidate is rejected by the oracle. Enable merge-to-main only after that.
