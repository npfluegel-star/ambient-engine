---
description: Drain the driving-style queue — review each mined candidate with its measured evidence, and on your explicit approval promote it to the always-on principle layer or the skill library
---

You drain the **driving-style** queue: candidate operating principles (`kind=style`) and
reusable procedures (`kind=procedure`) that Ambient mined from how the user actually works, each
GROUNDED in directly-measured session evidence. **The user is the sole grader.** Detection was
model-free; the ONLY model call is you phrasing the draft here. **Nothing lands in a home
without the user's explicit per-candidate approval.** You never edit a live principle or skill by
hand — promotion goes through the audited writers below.

`$ARGUMENTS` may be a `style_id` (review just that one), `skip-mine` (drain the existing queue
without mining fresh), or `de-confound` (the balanced-batch mode below). If empty, mine fresh then
drain the whole `proposed` queue — the normal "I'm doing my periodic review" case.

## De-confound batch mode (`$ARGUMENTS` = `de-confound`)

The taste/endorsement model (`drive/endorse.py`) is DORMANT because the gold set is genre-confounded:
historically every accept is `source=detector` and every reject another source, so a transparent
`(kind,source)` baseline out-ranks the model (AUC ~0.957) and it can never earn promotion. Break it by
grading a **same-source batch containing BOTH labels**:

1. Call **`propose_styles(spread=True)`** — relaxes the per-source quality floors so the WITHIN-source
   gradient surfaces (low-consistency detector techniques + marginal `what_works` phrasings, each carrying
   its REAL measured axes — nothing inflated).
2. Call **`style_batch("detector")`** and **`style_batch("what_works")`** — each returns the strongest
   (likely-accept) AND weakest (likely-reject) ungraded candidates of that one source.
3. Present each source's strong+weak candidates TOGETHER (pull `get_style` evidence), and grade each ON ITS
   MERITS via the drain flow below. Here a **REJECT is as valuable as an accept** — label variance within a
   source is the entire point. Aim for a shape like **~5 detector-rejects + ~5 what_works-accepts + ~5
   what_works-rejects**: rejects must land in the `detector` bucket (where accepts already live) AND accepts
   must land in a second source. A one-sided batch will NOT break the confound.
4. After grading, verify it worked: `./x -m ambient endorse-train` → success is `"promoted": true` with
   `genre_auc` fallen from ~0.957 into the ~0.6–0.75 band. (Accepts still promote via the audited writers;
   rejects just record the verdict — both are gold.)

## Do this

1. Unless `$ARGUMENTS` is `skip-mine`, call **`propose_styles()`** FIRST to mine + enqueue fresh
   candidates from your latest sessions (model-free; dedup drops anything already queued). Then
   call **`list_styles(status="proposed")`**. If empty, say so and stop.
2. Show the queue: one line per candidate — `[style|procedure] <signature>` + its measured axes
   (frequency/applicable_n, consistency, effectiveness). These are raw measured numbers, not a
   score — present them as-is.
3. For **each** candidate (or the one in `$ARGUMENTS`), in turn:
   a. Call **`get_style(style_id)`** and show the full evidence bundle: the metrics, the sample
      session instances, and the provenance session ids. This is what grounds the candidate —
      the user judges against DATA.
   b. **Phrase the draft** (your one model call). Pick a kebab-case `<name>`:
      - `kind=style` → `<name>` = `feedback-<slug>` (e.g. `feedback-verify-before-commit`).
        Draft `feedback-<slug>.md` in the EXACT memory schema:
        ```
        ---
        name: feedback-<slug>
        description: "<one-sentence rule, in the user's voice>"
        metadata:
          node_type: memory
          type: feedback
          originSessionId: <the FIRST session id from the candidate's provenance>
        ---

        <lead paragraph stating the rule, citing the measured evidence (e.g. "18/20 sessions")>

        **Why:** <why it matters, grounded in the measured facts>

        **How to apply:** <when/where to apply it; add a [[wikilink]] to the node it governs, e.g. [[ambient-project]]>
        ```
      - `kind=procedure` → `<name>` = `<slug>`. Draft `SKILL.md` per the skill contract
        (`~/.claude/skills/README.md`): `---` frontmatter `name: <slug>` + `description:` (what
        + WHEN), then an `# H1` and a numbered procedure body. Add `kind: procedure` and a
        `provenance:` line (both safe — the validator ignores unknown single-line keys).
   c. Show the user the drafted artifact + its destination home, and **ask him explicitly: promote
      this one?** Wait for his answer. Silence / "skip" / "no" = reject. Approval is per-candidate.
   d. **On approve — stage the draft, then run the audited writer, then record the verdict:**
      - `kind=style`: write the draft to
        `~/.claude/projects/-Users-you/memory/.pending-principles/<name>/<name>.md`, then run
        `python3 ~/.claude/projects/-Users-you/memory/promote_principle.py <name>`.
      - `kind=procedure`: write the draft to `~/.claude/skills/.pending/<name>/SKILL.md`, then run
        `python3 ~/.claude/skills/promote_skill.py <name>`.
      - Then call **`grade_style(style_id, "accept")`**.
      - If the writer ABORTS (clobber / collision / invalid schema), report the reason, do **not**
        call grade_style accept, and move on — never force it.
   e. **On reject:** call **`grade_style(style_id, "reject", note="<the user's reason>")`**. Nothing is
      written to any home. The note is the strong training signal — capture why.
4. After the pass, validate + report:
   - `python3 ~/.claude/skills/validate_skills.py` (procedures)
   - `python3 ~/.claude/projects/-Users-you/memory/promote_principle.py --validate` (principles)
   - Report what promoted, the MEMORY.md / CHANGELOG lines added, and what was rejected.

**Never** promote a candidate the user didn't approve. **Never** write a live principle or skill except
via `promote_principle.py` / `promote_skill.py`. Be terse; make each decision unambiguous so
approval is explicit. Every accept records a verdict — that gold set is how "what counts as real
style" learns the user's grading function over time.
