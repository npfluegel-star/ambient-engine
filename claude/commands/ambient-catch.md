---
description: Load the latest Ambient catch (pre-assembled context) and act on it
---

You have access to the **ambient** MCP server, which is the user's local context
engine. The user just acted on a surfaced "catch" — a moment Ambient flagged as
worth attention (e.g. they returned to a deal right after a meeting).

Do this:

1. Call the ambient tool **`get_catch`** (no arguments → latest catch). If the
   user passed a catch id in `$ARGUMENTS`, pass it as `catch_id`.
2. Read the returned ContextBundle: `entity`, `headline`, `rationale`,
   `recent_activity`, `related_meetings`, `semantic_hits`, `summary`, and
   `suggested_prompt`.
3. If you need more depth, call `context_for(entity)` and
   `recall_recent_activity()` to enrich.
4. Then carry out the bundle's `suggested_prompt` for the user — using their
   other connected tools (Affinity, Gmail/Outlook, etc.) as needed.
   Draft, don't send: propose the next step and let the user approve.
5. **Record the outcome (mandatory — this is how Ambient learns).** Once the user
   responds: if he approves the draft → `grade_catch(catch_id, 'good')` AND
   `record_teacher_output(task=<suggested_prompt>, output=<the approved text>)`; if
   it's a deal call he confirms → `record_decision(company, decision, rationale)`; if
   he dismisses it → `grade_catch(catch_id, 'bad', note=<why, if given>)`. Then print
   one line: **Recorded:** <what you wrote>. Don't end the turn with an approved item
   unrecorded.

Lead with a one-line orientation ("You're back on **{entity}** after
{rationale}"), then the drafted next step. Be terse and concrete.
