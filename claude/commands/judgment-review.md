---
description: Drain the judgment-draft queue — review each structured decision record (situation / rejected / chosen / why) and, on the user's explicit verdict, certify it into the clean taste oracle or discard it
---

You drain the **judgment-draft** queue: structured decision records that interactive sessions drafted
when the user made a real judgment call — a correction, a taste call, a reframing, or a rebuild. Each is a
reconstruction of a moment: the **situation**, the approach he **rejected**, the direction he **chose**,
and **why**. **The user is the sole certifier.** The model drafts; the user certifies — this human-in-the-loop
step is the correlated-bias guard (a Claude-reconstructed "what the user rejected" is not gold until the user
confirms it). Only certified records become the clean taste oracle that anything may later train on.

`$ARGUMENTS` may be a `judgment_id` (review just that one). If empty, drain the whole `drafted` queue —
the normal "I'm doing my periodic review" case.

## Do this

1. Call **`list_drafts()`**. If empty, say so and stop.
2. Show the queue: one line per draft — `[kind] <chosen, trimmed>` — so the user sees the shape at a glance.
3. For **each** draft (or the one in `$ARGUMENTS`), in turn:
   a. Show the full record clearly:
      - **kind** (correction / taste / structure / rebuild)
      - **Situation:** …
      - **Rejected (road not taken):** …
      - **Chosen (his steer):** …
      - **Why:** …
   b. Ask the user explicitly: **certify this record?** Options he can give:
      - *certify* — it's an accurate capture of his judgment.
      - *certify with edits* — mostly right; he corrects a field (situation/chosen/rejected/why).
        Pass the corrected fields as `edits`.
      - *discard* — misread the moment, or not a real judgment.
      Wait for his answer. Silence / "skip" = leave it drafted (revisit later); do not certify.
   c. **On his verdict**, call **`certify_judgment(judgment_id, verdict, edits=…)`**:
      - certify → `verdict="certify"` (with `edits={...}` if he corrected anything).
      - discard → `verdict="discard"`.
4. After the pass, report: how many certified, how many discarded, how many left drafted, and the
   running size of the certified oracle (`my_judgments`).

**Never** certify a record the user didn't confirm. The `why` field is the strongest signal — if his
reasoning was misreconstructed, fix it via `edits` before certifying; a wrong rationale poisons the
oracle. Be terse; make each decision unambiguous so the verdict is explicit. This certified set is the
foundation the whole "learn how the user thinks" program was missing — treat it as precious.
