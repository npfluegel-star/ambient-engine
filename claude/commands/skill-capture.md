---
description: Distill ONE reusable procedure from this session into a candidate SKILL.md in .pending/ — never touches the live library
---

You capture reusable procedures from the current session as **candidate** skills. You already
have this whole conversation in context — there is no transcript file to read. Your job is to
distill the single most reusable procedure demonstrated here into a well-formed `SKILL.md`
staged in `~/.claude/skills/.pending/`. **You write ONLY to `.pending/`. You never create,
edit, move, or delete anything in the live library** (the top-level dirs of `~/.claude/skills/`).

`$ARGUMENTS` may name or hint the skill (e.g. `docsend-grab` or "the way we debugged the hook").
If empty, pick the ONE procedure from this session most worth reusing later — a repeatable
technique, not a one-off answer. Capture exactly one; if several qualify, choose the best and
say what you skipped.

## Do this

1. Decide the skill: a kebab-case `name` and a third-person `description` that says *what it does
   and WHEN to use it* (this is what triggers the skill later — make it specific).
2. Choose the path `~/.claude/skills/.pending/<name>/SKILL.md`. **Never clobber:**
   - If that dir does not exist → create it and write the candidate.
   - If it exists, read the existing SKILL.md. If your new draft is byte-identical → **refuse**
     (report "already staged, no change") and stop. If it differs → write a new sibling
     `~/.claude/skills/.pending/<name>-v2/` (increment the suffix until the path is free).
     Never overwrite an existing candidate.
3. Write the `SKILL.md`: `---`-fenced frontmatter with `name:` (must equal the directory basename,
   kebab-case) and `description:`, then an `# H1` title and a tight, numbered procedure body —
   the actual steps, gotchas, and any commands, drawn from what worked in THIS session.
4. Validate and report: run
   `python3 ~/.claude/skills/validate_skills.py`
   and show the path you wrote plus the result. If validation flags your candidate, fix the
   frontmatter and re-run.

Do not promote anything — promotion is a separate, approval-gated step (`/skill-promote`).
Be terse. Report the candidate path, its `name`/`description`, and the validate result.
