---
description: Front-load an autonomous run — state the goal, the invariants that must hold, your escalation appetite, and the scout budget ONCE. The run then executes against it: the surrogate clears routine checkpoints, scouts explore alongside, and only meaningful branches come back to you.
---

You are setting up a BRACED RUN — the deadlift. The user states the rigid core ONCE, up front; then the core moves
autonomously and he only sees the finished work + genuinely meaningful branches. Your job is to capture the brace
crisply and kick off the run.

## Do this

1. **Capture the brace** from the user's request (ask only for a genuinely-missing rigid piece — don't interrogate):
   - **goal** — the end state. This is the ONLY thing that stays rigid; the approach can flex.
   - **invariants** — the must-holds (e.g. "never touch auth", "keep it keyless", "no external calls"). The
     stabilizer flags any drift from these.
   - **escalation thresholds** — his appetite: `scope_files_cap`, `scope_actions_cap`, `scope_tokens_cap` (how big
     before pull-me-in), and how novel is "novel enough". Default to sensible caps; only ask if he signals a tight/
     loose run.
   - **scout_budget** — how many generative scouts fan out per phase (default 4).
2. Call **`set_brace(run_id, goal, invariants, thresholds, scout_budget)`** with a fresh `run_id` (e.g. a short slug
   of the goal + a timestamp).
3. **Kick off the run** and DRIVE IT — do not park for "go" at each step (that useless "go" is exactly what this
   eliminates). At each checkpoint:
   - `bump_run_budget(run_id, files=…, actions=…)` as you do work.
   - `checkpoint_decision(action_class, context, run_id)` — CLEAR → keep moving (you may re-frame the approach within
     the goal); ESCALATE → surface a tight framed decision to the user, naming the axis + pulling top `scout_ideas`.
   - fan out `dispatch_scouts(task, scout_budget)` at phase boundaries — deposit their ideas; auto-integrate only a
     measured win via `consider_scout_idea`.
   - periodically `check_drift(run_id, state_summary, violated_invariants)` — a drift escalates.
4. When the goal is met, present the FINISHED work + a tight log: what the surrogate cleared, what scouts contributed
   (integrated vs surfaced), and every branch that escalated. That's the whole interaction the user wanted — set it, then
   see the result + the meaningful forks.

## Rules
- **Keep the core moving.** Only stop for a genuine meaningful branch (irreversible/outward, big scope/cost, novel).
  Never convert routine sequencing into a "should I continue?" checkpoint — that's the anti-pattern this kills.
- **The goal is the brace; the approach flexes.** Re-frame freely within the goal; log each pivot.
- **Escalate with options, not from scratch** — attach the relevant scout alternatives so the user decides fast.
