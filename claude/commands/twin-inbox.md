---
description: Drain Ambient's queue of proposed work — draft each in the user's voice for approval
---

You have access to the **ambient** MCP server, the user's local context engine. Ambient
has been watching his work and queued a set of proposals (catches) — CRM notes to
write, follow-ups to send, threads to close, deals to revisit. This is his "twin
inbox." Drain it AS THE USER'S TWIN: do each proposed task in his actual voice, but
**propose only — never send or write to an external tool without his approval.**

Do this:

1. Call **`list_catches`** (status `'new'`). You get a ranked list of proposals,
   each with `catch_id`, `headline`, `rationale`, and `suggested_prompt` (the work).
   If `$ARGUMENTS` has a number, drain at most that many (default: top 5 by relevance).
2. Briefly show the user the queue (one line each: headline + why it surfaced).
3. Call **`twin_context`** ONCE with `task` = "draft the user's queued follow-ups" to load
   his voice + habits + current focus for the whole batch.
4. For EACH catch, in priority order:
   a. `get_catch(catch_id)` for the full bundle (entity, activity, meetings, summary).
   b. Carry out its `suggested_prompt` in the user's voice, grounded in `twin_context`
      (`voice_refs` for tone, `prompting_tips` for style). Use `recall(query)` if you
      need more of how he's written about this entity before.
   c. Produce the DRAFT (the CRM note, the email, the close-out plan) — do not send.
5. Present all drafts together for the user to approve, edit, or skip — one block each,
   clearly labeled with the entity/headline.
6. On his approval of an item: carry it out via the right connector (Affinity / Gmail
   or Outlook, etc.), then call `grade_catch(catch_id, 'good')` AND
   `record_teacher_output(task=<the suggested_prompt>, output=<your approved final text>)`
   — your approved draft becomes a teacher example that distills into the user's local twin.
   If he skips one, `grade_catch(catch_id, 'bad', note=<his reason if given>)`. Never act
   on an item he hasn't approved.
7. **MANDATORY closing ledger.** End by printing exactly what you recorded: **Recorded:**
   X teacher examples · Y grades. Every approved draft MUST appear — if you approved one
   without calling `record_teacher_output`, that's a bug; go back and make the call. This
   is the whole point: approvals → corpus → a twin that improves.

Be terse and concrete. Lead with the queue, then the drafts. The user approves every send.
