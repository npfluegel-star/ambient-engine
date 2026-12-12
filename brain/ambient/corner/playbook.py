"""The Corner — playbook.

The intellectual core: for each technique, the frontier-practice *move*, the **reveal**
(taught the first time — full answer), and the **reach** (withheld afterward — names the
signature, poses the question, does NOT hand over the move). "Make me reach" delivers the
reveal once, then reaches forever until the technique internalizes.

Co-authored from frontier practice, not mined from the user's data (rung-6 is above him).
Text is terse and imperative — a coach in the corner, not a lecture.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Technique:
    name: str
    rung: int
    tier: str            # "live" | "debrief"
    reveal: str          # taught once (state: unseen -> exposed)
    reach: str           # withheld prompt (state: reaching); makes him reach
    live_reveal: str = ""  # terse, present-tense teach for the mid-build surface
    live_reach: str = ""   # terse, present-tense reach for the mid-build surface


PLAYBOOK: dict[str, Technique] = {
    "subagent-fan-out": Technique(
        name="subagent-fan-out", rung=4, tier="live",
        reveal=(
            "You just drove a wide change ({evidence}) as one linear thread. The rung-4 "
            "move: **spec the change, then fan out subagents in parallel** — one per "
            "INDEPENDENT slice (a read, or a write to non-overlapping files) — and let them "
            "run concurrently. But keep DEPENDENT writes — anything touching a shared file, "
            "type, schema, or public API — on ONE writer: parallel agents making conflicting "
            "decisions is the trap. **Parallelize reads wide; linearize dependent writes.** "
            "One thread editing N *independent* files is you doing the orchestrator's job by "
            "hand. Next wide change: plan first, split by what's truly independent, delegate."),
        reach=(
            "Look at the *shape* of how you drove that change ({evidence}). There was a "
            "higher-leverage move you didn't reach for. What was it — and why didn't the "
            "work get parallelized?"),
        live_reveal=(
            "You're wide in one thread ({evidence}). Stop — fan out the INDEPENDENT slices "
            "(reads + writes to non-overlapping files) to parallel subagents now; keep any "
            "writes that share a file/type/schema/API on ONE writer. Reads wide, dependent "
            "writes linear — before you brute-force the rest."),
        live_reach=(
            "You're {evidence} — still one linear thread. What's the move before you go "
            "further here?"),
    ),
    "verify-before-commit": Technique(
        name="verify-before-commit", rung=3, tier="live",
        reveal=(
            "You committed code and **never ran a test the whole session** ({evidence}). "
            "The rung-3 discipline: before you commit, *prove it isn't broken* — run the "
            "suite, or write one assertion, or at minimum execute the path you changed. "
            "Committing unverified is how silent regressions ship. Make 'did I verify?' the "
            "reflex before every commit."),
        reach=(
            "You committed with zero verification this session ({evidence}). What should "
            "have happened between the last edit and `git commit` — and what would it have "
            "caught?"),
        live_reveal=(
            "About to commit with **no tests run this session** ({evidence}). Verify first — "
            "run the suite or exercise the path you changed. Committing unverified is how "
            "silent regressions ship."),
        live_reach=(
            "You're about to `git commit` and haven't verified this session ({evidence}). "
            "What should happen before you do?"),
    ),
    "build-an-eval": Technique(
        name="build-an-eval", rung=5, tier="debrief",
        reveal=(
            "You changed behavior-bearing code ({evidence}) but built **no eval** to prove "
            "it got *better*. A test proves not-broken; an **eval** proves *better* — a "
            "handful of cases with a metric you can re-run. This is the ML-engineer habit: "
            "you don't eyeball a ranking/prompt/detector change, you *measure* it against a "
            "golden set. Next time you touch a quality surface, build the 5-case eval first."),
        reach=(
            "You changed a quality surface ({evidence}) and shipped on eyeball. How do you "
            "*know* it's better, not just not-broken? What would you have had to build to "
            "answer that with a number?"),
    ),
    "stop-flogging-a-stuck-model": Technique(
        name="stop-flogging-a-stuck-model", rung=5, tier="debrief",
        reveal=(
            "You re-prompted the same ask several times ({evidence}) — the model was stuck "
            "and you kept flogging it. Rung-5 move: after the *second* miss, **change the "
            "shape**, don't re-word the same prompt. Give it more grounding, switch model or "
            "effort, decompose the task, or hand it the file it's missing. Repeating "
            "yourself is a signal the *framing* is wrong, not the model."),
        reach=(
            "You re-prompted the same thing several times this session ({evidence}). The "
            "model wasn't the bottleneck there — what was, and what should you have changed "
            "after the second try instead of re-wording?"),
        live_reveal=(
            "You've re-prompted the same ask {evidence}. Stop re-wording — **change the "
            "shape**: more grounding, a different model or effort, decompose it, or hand it "
            "the file it's missing. Repeating yourself means the framing is wrong."),
        live_reach=(
            "That's {evidence} on the same ask. Re-wording isn't the move — what is?"),
    ),
    "reproduce-before-fix": Technique(
        name="reproduce-before-fix", rung=3, tier="live",
        reveal=(
            "You went straight at the fix ({evidence}) without reproducing the bug first. "
            "The rung-3 move: **make it fail on demand before you touch the code** — a "
            "failing test, or at minimum the exact command that shows the break. Without a "
            "repro you cannot tell a fix from a coincidence, and you have nothing that will "
            "catch the regression later. Repro first, then fix, and the test is free."),
        reach=(
            "You fixed that without first making it fail ({evidence}). How do you know the "
            "fix is what changed the behavior — and what would you re-run to prove it's "
            "still fixed in a month?"),
        live_reveal=(
            "You're editing to fix without a repro ({evidence}). Make it fail first — a "
            "failing test or the exact failing command — then fix. Otherwise you can't tell "
            "a fix from a coincidence."),
        live_reach=(
            "You're about to fix this and nothing has reproduced it yet ({evidence}). What "
            "should exist before the first edit?"),
    ),
    "research-before-build": Technique(
        name="research-before-build", rung=4, tier="live",
        reveal=(
            "You started editing almost immediately ({evidence}). The rung-4 move: **read "
            "the code before you change it** — grep for the existing pattern, find who calls "
            "it, check whether the thing you're about to write already exists. Most wasted "
            "work is re-implementing something already in the repo, or breaking a caller you "
            "never looked at. Ten minutes reading buys back an hour of rework."),
        reach=(
            "You went from the ask to the first edit almost immediately ({evidence}). What "
            "did you not know about this code yet — and what would you have found if you'd "
            "looked first?"),
        live_reveal=(
            "You're editing with very little reading behind it ({evidence}). Stop — grep for "
            "the existing pattern and find the callers before you change this. The thing you "
            "are writing may already exist."),
        live_reach=(
            "You're {evidence} with almost no reading first. What should happen before the "
            "next edit?"),
    ),
    "subagents-for-search": Technique(
        name="subagents-for-search", rung=4, tier="live",
        reveal=(
            "This session was search-heavy and you drove all of it yourself ({evidence}). "
            "The rung-4 move: **delegate exploration** — hand the sweep to a read-only "
            "subagent and keep the conclusion, not the file dumps. Searching is the single "
            "most delegable thing you do: it is wide, read-only, and you only need the "
            "answer. Reading it all in the main thread burns the context you need to decide."),
        reach=(
            "You did a lot of searching by hand this session ({evidence}). Which part of "
            "that did you actually need to read yourself — and what should have been "
            "someone else's job?"),
        live_reveal=(
            "You're deep in a manual sweep ({evidence}). Hand it to a read-only subagent — "
            "you want the conclusion, not the file dumps, and the main thread's context is "
            "worth more than the search."),
        live_reach=(
            "That's {evidence} of searching in the main thread. What's the higher-leverage "
            "way to run this?"),
    ),
    "incremental-commits": Technique(
        name="incremental-commits", rung=3, tier="live",
        reveal=(
            "You landed a substantial change as one commit ({evidence}). The rung-3 move: "
            "**commit in slices that each stand alone** — one behavior per commit, each one "
            "revertable on its own. A mega-commit is un-reviewable, un-bisectable, and "
            "all-or-nothing to roll back. Split by intent, not by file."),
        reach=(
            "That change went in as a single commit ({evidence}). If one piece of it turns "
            "out to be wrong next week, what do you do — and what would you have needed?"),
        live_reveal=(
            "This is shaping into one large commit ({evidence}). Land it in slices instead — "
            "one behavior each, each revertable alone. Mega-commits can't be bisected and "
            "can't be partially rolled back."),
        live_reach=(
            "You're {evidence} toward a single commit. What's the better shape here?"),
    ),
}

# `drive/detectors.py` names the same technique `dont-thrash`; the Corner named it
# `stop-flogging-a-stuck-model`. `mirror._under_used_frontier` looks techniques up by the
# DETECTOR's name, so without this alias the lookup silently returned None and the ceiling
# never fired. Keep both keys pointing at one Technique.
PLAYBOOK["dont-thrash"] = PLAYBOOK["stop-flogging-a-stuck-model"]


def technique(name: str) -> Technique | None:
    return PLAYBOOK.get(name)
