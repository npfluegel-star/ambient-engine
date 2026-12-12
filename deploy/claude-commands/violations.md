---
description: Drain the LAW 6 violation queue — the principles the user keeps having to enforce by hand — and on his explicit per-item verdict record promote (route to /plan for a supervised hook or rule) or no
---

You drain the **violation-candidate** queue (LAW 6): principles the user has had to intervene on
REPEATEDLY (redline / rebuild / pivot / correct), which means the soft nudge isn't holding. Recurring
friction → a tool; a recurring rule-VIOLATION → a harness-enforced rule or hook, the one rung the model
can't ignore under context pressure. **The user is the sole oracle** — his promote-rate IS the ladder's
precision signal. A `promote` routes to `/plan` for a SUPERVISED build. Nothing here auto-generates,
auto-wires, or auto-installs a hook.

This command exists because it didn't. The `SessionStart` hook (`deploy/violations-surface-hook.py`) has
been telling the user to "Run /violations to review" on every session start — an earlier audit counted about
**619 lifetime firings** — and
the command was never written. So the queue has **14 candidates and ZERO verdicts ever recorded**, and
`promote_rate` is `None` for want of a drain. The point of this pass is that the queue can finally drain,
so **every item must end in a recorded verdict or an explicit skip** — never a summary with nothing written.

`$ARGUMENTS` may be a `principle_id` (review just that one) or `no-rescan` (drain what's already queued
without re-mining episodes). If empty, rescan then drain the whole open queue.

## Read this before you present anything

The detector is **currently mining its own output**. As of 2026-07-29, 13 of the 14 open candidates have
`principle_text` like *"He likely steered this way to ensure thoroughness and alignment…"* and an
`example` that begins `Stop hook feedback: [Ambient — the standard gate: floor + ceiling] …`. Those are
not principles the user holds — they are the model's inferred `principle` field written over episodes whose
`user_action` is **Ambient's own injected gate text**. The top one is credited with 65 recurrences.

So: **do not present these as if they were the user's rules.** Group them as the noise cluster they are, name
the cause in one line, and let him clear the whole group with a single `no` if he wants. Then flag the
detector defect explicitly at the end of the pass (see step 5) — the queue being full of the gate's own
prose is a bug in `brain/ambient/engine/violations.py::_canonical`, not a backlog of the user's principles.

Also: **every open candidate is `mechanizable=0`**. Only a mechanizable principle can become a
deterministic hook, so today a `promote` means *"write me a rule / harden the gate"*, NOT *"a hook is
ready to build."* Do not offer a hook you cannot build.

## Do this

1. Call **`violation_report()`** (pass `rescan=False` if `$ARGUMENTS` is `no-rescan`). If `open` is
   empty, say exactly that — *"nothing recurring is awaiting a verdict"* — report `summary`
   (`total`, `by_verdict`, `promote_rate`) and stop. An empty queue is a real, good answer; never
   manufacture candidates to have something to show.
2. Show the queue in ONE table, highest `score` first, with the honest split up front:
   `[HOOK-ABLE|needs-rule] <count>× — <principle_text trimmed>`. Separate the **real** candidates from
   the **gate-echo noise cluster** described above, and say how many are in each. The user should see the
   shape — and how much of it is junk — before he reads a single item.
3. For **each real candidate** (or the one in `$ARGUMENTS`), in turn:
   a. Show it plainly:
      - **principle:** `<principle_text>` — and its `principle_id` (the key the verdict is recorded on)
      - **recurrences:** `<count>` (times the user had to intervene) · **score:** `<score>`
      - **mechanizable:** yes/no · **suggested hook:** `<hook_kind>` (only if mechanizable)
      - **a concrete instance:** `<example>` — the turn where he stepped in. If the example is harness
        text rather than something the user wrote, SAY SO; that is evidence about the detector, not about him.
   b. Ask him explicitly: **promote this one?** His options:
      - *promote* — he wants it enforced, not merely nudged.
      - *no* — not a real recurring rule, or he's fine handling it by hand.
      Wait for his answer. Silence / "skip" = leave it open (revisit next pass); do not record a verdict.
   c. **On his verdict**, call **`record_violation_verdict(principle_id, verdict, note=...)`** with
      `verdict="promote"` or `"no"`, and put his own words in `note` — the reason is the training signal,
      and it is the only field that can teach the detector what a real violation looks like.
      Check the returned `{"recorded": true}`. If it comes back false, the `principle_id` didn't match:
      re-read it from the report (it is a normalized text slug, easy to mangle) and retry once.
   d. **On promote**, and only after the verdict is recorded: hand it to `/plan` in one line — the
      enforcement the user wants, and whether it's a deterministic hook (`mechanizable=1`, with the
      `hook_kind` as the starting design) or a rule/gate change (`mechanizable=0`). Do not build it here.
4. For the noise cluster: offer the single bulk `no`. If he takes it, call
   `record_violation_verdict(principle_id, "no", note="gate-echo: detector mined Ambient's own Stop-hook
   text as a principle")` for **each** id in the group — the queue only drains through real writes.
5. Report, in this order:
   - how many promoted, how many `no`, how many left open, and the new `promote_rate` from `summary`.
   - the count of items actually WRITTEN this pass. If that is 0, say so — a pass that surfaces 14 items
     and records nothing leaves the loop exactly as broken as it was before this command existed.
   - the detector defect, if the gate-echo cluster was present: `engine/violations.py` accepts any
     model-inferred `principle` string as a candidate key, so Ambient's own injected Stop-hook feedback
     recurs as a "principle the user keeps enforcing". Recommend the filter (drop episodes whose
     `user_action` starts with `Stop hook feedback:` / `[Ambient —`) and, if the user wants it fixed now,
     route THAT to `/plan`.

**Never** record a verdict the user didn't give, and never invent a `mechanizable` claim the row doesn't
carry. A `promote` is a request for a supervised build, not a build. Be terse — one screen per item, so
each verdict is unambiguous.
