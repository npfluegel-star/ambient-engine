---
description: Review the live skill library and write a dated curation report to .curation/ — proposes merges/deletes, mutates nothing live
---

You review the LIVE skill library and write a curation report. You **make ZERO mutations to any
live skill** — you only read them and write a single report file under `~/.claude/skills/.curation/`.
Applying any proposal is a separate, approval-gated act that goes back through `/skill-promote`
(or a manual edit the user makes himself); curation only recommends.

`$ARGUMENTS` may narrow the focus (e.g. a theme or a specific skill); if empty, review the whole
live library.

## Do this

1. Run the deterministic validator and read its output — this gives you the machine-found signal:
   `python3 ~/.claude/skills/validate_skills.py`
   Note its `ERRORS`, `WARN: OVERLAP`, and `OK` sections.
2. Read the live skills: the `SKILL.md` of each top-level dir in `~/.claude/skills/` (skip
   `.pending/`, `.curation/`, and root files). Understand what each does.
3. Write the report to `~/.claude/skills/.curation/report-<YYYY-MM-DD>.md` covering:
   - **Duplicates / overlaps** — start from the validator's overlap warnings, then add your own
     judgment on near-duplicates.
   - **Stale / likely-dead** — skills that look superseded, never-triggered, or outdated. This is
     your judgment as an interactive reviewer; flag, don't delete.
   - **Proposed merges / deletes / renames** — concrete, per-skill proposals, each with a one-line
     rationale and the exact follow-up (e.g. "merge B into A, then re-promote A via /skill-promote").
   - **Validator errors**, if any, verbatim.
4. Report the path you wrote. Do NOT touch any live skill.

The report is advice, not action. Every change it proposes must be applied deliberately later —
never from this command. Be terse and specific; prefer concrete proposals over vibes.
