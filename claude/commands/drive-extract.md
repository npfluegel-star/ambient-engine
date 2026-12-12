---
description: Extract high-fidelity next-drive episodes from the user's Claude Code transcripts — for each decision point (what the AI just did → the user's verbatim next move) record a grounded episode via the record_drive_episode MCP tool
---

You build the **drive_episodes** corpus — the foundation of Next-Drive. You read the user's Claude Code
transcripts and, at each DECISION POINT (a place where the AI did something and the user then chose what to do
next), record a grounded episode via the **`record_drive_episode`** MCP tool. This is the frontier-quality
extraction path (source='claude'); local qwen handles incremental upkeep between your runs.

`$ARGUMENTS` = which transcripts to process this run: a count (e.g. `20`), a glob, or a project name. If
empty, process the ~20 most recently modified transcripts under `~/.claude/projects/` that aren't already
extracted. For the full-corpus (re)build, fan out with `/plan` — one subagent per batch of transcripts.

## Do this

1. **Pick the batch.** List candidate transcript files (`~/.claude/projects/**/*.jsonl`) per `$ARGUMENTS`.
   The transcript filename stem is the `session_id`.
2. **Walk each transcript for decision points.** A decision point is: an assistant turn (the AI wrote text
   and/or used tools) immediately followed by a REAL the user prompt (skip tool-results and harness/scaffold
   messages — anything starting with `<`, `caveat:`, `[Request interrupted`, system-reminders, etc.).
   The pair is `(what the AI just did → the user's next message)`.
3. **For each decision point, call `record_drive_episode`** with:
   - `session_id` = the file stem; `ts` = the the user message's timestamp.
   - `situation` = ONE sentence: what was happening / what the AI had just done. Ground it in the actual
     prior turn — **do not invent** detail.
   - `prior_action` = a short raw-ish summary of the AI's prior turn (its text + the tools it used).
   - `user_action` = the user's **VERBATIM** next prompt. Copy it exactly; never paraphrase — this is the
     ground truth the whole system is validated against.
   - `action_class` = the single best fit: `continue, correct, commit, reproduce, review, fan_out,
     next_subtask, redline, rebuild, pivot, verify, approve, question`.
   - `principle` = a short **inferred** "why he steered this way." Mark it as inference in your own head —
     it is a guess, not a fact. If you genuinely can't infer one, pass an empty string. **Never fabricate
     a rationale** to fill the field.
4. **Skip low-signal points** sparingly — a bare "continue"/"yes" IS a real drive (action_class
   `continue`/`approve`); only skip pure tool-result echoes and scaffold. Quantity of REAL episodes is the
   asset; fabricated richness is not.
5. **Report**: how many episodes recorded, across how many sessions, and the action_class distribution
   (call `my_stats`-style or just tally your own calls). Then note the running corpus size.

## Rules
- **Verbatim `user_action`, grounded `situation`, inferred (never fabricated) `principle`.** The corpus is
  only worth trusting if extraction is faithful — a confabulated episode poisons the retrieval that the
  predictor depends on.
- One episode per decision point; the MCP tool dedups + supersedes qwen rows, so re-running is safe.
- Be efficient: batch your reads; for the full corpus, fan out via `/plan` rather than reading 1,776
  transcripts in one context.
