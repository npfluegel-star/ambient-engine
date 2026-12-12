---
description: Review staged candidates in .pending/ and, for each one you explicitly approve, move it into the live skill library
---

You promote **candidate** skills from `~/.claude/skills/.pending/` into the LIVE library. This is
the ONLY command that writes to the live library, and it does so **only after per-candidate
approval from the user**. Promotion runs through the single audited writer
`~/.claude/skills/promote_skill.py` — you never `mv` or edit live skills by hand.

`$ARGUMENTS` may name one candidate to consider; if empty, walk the whole `.pending/` list.

## Do this

1. List candidates: `ls ~/.claude/skills/.pending/` (each subdir is one candidate). If none, say so
   and stop.
2. For **each** candidate (or the named one), show its frontmatter `name` + `description` and a
   one-line summary of its body, then **ask the user explicitly**: promote this one? Wait for his
   answer. Approval is per-candidate — silence or "not that one" means skip it.
3. On an explicit yes, run:
   `python3 ~/.claude/skills/promote_skill.py <name>`
   This moves `.pending/<name>/` → live and appends one dated line to
   `~/.claude/skills/CHANGELOG.md`. If it aborts (clobber, collision, invalid frontmatter),
   report the reason and move on — do not force it.
4. After the pass, run `python3 ~/.claude/skills/validate_skills.py` and report what moved plus
   the CHANGELOG lines that were added.

**Never** promote a candidate the user did not approve. **Never** write to a live skill except via
`promote_skill.py`. Be terse; surface each decision clearly so approval is unambiguous.
