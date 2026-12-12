---
description: Drain the user's whole Ambient queue in one pass — and FEED the flywheels (record every approval)
---

You have the **ambient** MCP server (the user's local context engine). This is his daily driver: surface
everything waiting, do it AS THE USER'S TWIN in his voice, and — critically — **record every approval so the
twin and decision journal actually learn.** Propose only: draft, never send; nothing external happens
without the user's explicit per-item approval.

If `$ARGUMENTS` is a catch id, drain just that one. Otherwise drain the whole queue.

## Steps

1. **Orient.** Call `list_catches` (status `'new'`) and `decision_review`. Open with a one-line scoreboard:
   "📥 N to draft · M decisions to confirm · K owed replies · J outcomes due."
2. **Load voice once.** Call `twin_context(task="drain my ambient queue")` — use `voice_refs` for tone and
   `prompting_tips` for style on everything below. Don't call it again per item.
3. **Drain each item, in priority order.** For each catch: `get_catch(catch_id)`, then act by type — produce
   the DRAFT in the user's voice, show it, and get his yes/no. **Then immediately do the matching record call
   BEFORE the next item** (this is non-negotiable — it's how the system learns):
   - **draft / follow-up / owed-reply / affinity note** → on approve: `grade_catch(id, 'good')` **and**
     `record_teacher_output(task=<the catch's suggested_prompt>, output=<your approved final text>)`.
   - **decision_prompt** (or any deal call the user states) → `record_decision(company, decision, rationale,
     confidence)` once he confirms the call. `decision` ∈ pass | invest | follow | diligence | track.
   - **decision_review** → fetch the outcome (Harmonic/Affinity), then `record_decision_outcome(decision_id,
     outcome, was_right)`.
   - **skip / not useful** → `grade_catch(id, 'bad', note=<his reason if given>)`.
   Only after approval, carry the action out via the right connector (Affinity / Gmail-Outlook). **Never send anything he hasn't approved.**
4. **Log decisions by phrase too.** If the user says anything like "log: passed on Acme, too early" or "we're
   diligencing Acme," call `record_decision` directly — no catch required.
5. **MANDATORY closing ledger.** End EVERY run by printing exactly what you recorded this pass:
   > **Recorded:** X teacher examples · Y decisions · Z grades · W outcomes.
   If you approved an item but didn't make its record call, that's a bug — go back and make it. Every
   approval must appear in this ledger. This is the whole point: approvals → corpus → a twin that improves.

Be terse. Lead with the scoreboard, then the drafts. The ledger is the last thing you print.
