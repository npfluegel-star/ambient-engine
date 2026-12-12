# The Deeper Dream — the next conceptual layer beyond the 6 Laws

## Context
The user asked to step back, count what's built, and dream DEEPER than the Ceiling Atlas — past the lab-published
frontier, into niche workflows, cross-domain transfers, and the still-theoretical. Six research agents swept:
self-improving/open-ended systems, verified-synthesis/neurosymbolic, cross-domain transfer, obscure individual
tradecraft, human cognition/taste, and self-maintaining systems/agent societies. This is the durable synthesis
(companion to `~/ambient/docs/ceiling-atlas.md`). Nothing is built yet — it's the dream + the honest map.

## THE ONE REALIZATION THAT REFRAMES EVERYTHING
**The user built the bottleneck first.** Independently, every corner of the 2024–2026 frontier converged on the same
finding: his **verifier/judgment layer (the Standard + oracle-grounded verification) is the exact asset the whole
frontier is missing.** AlphaEvolve, the Darwin-Gödel Machine, ADAS, the generation-verification-gap theory, the
self-reward *collapse* literature, the Always-On-Agents survey — all say it: open-ended self-improvement is a
dangerous open-loop trap WITHOUT a grounded verifier the system can't rewrite, and becomes *safe* the moment you
have one. **That single asset flips most of the "lab-only / too dangerous" frontier into "deployable by the user."**

The deepest reframe (Schaul's *Boundless Socratic Learning* + the sharpening theory): his whole system is a
**generation-verification-gap exploitation engine.** His CEILING = the gap between his verifier and his generator;
every self-improvement iteration's budget IS that gap. Corollary (a theorem, not advice): a closed system can
improve its *behavior* but cannot self-correct its own *feedback*. **So the one thing to protect above all is the
Standard itself — keep it human-anchored and version-frozen; every self-modifying loop is safe only to the depth
its evaluator stays outside the loop's reach.**

## The 6 conceptual pillars (the Deeper Dream)

### PILLAR 1 — Self-improvement, now SAFE for you (the "nothing stays sacred" endgame)
Because you own the oracle, you can run the moves that are open-loop traps for everyone else:
- **DGM/ADAS archive over your OWN code** (arXiv 2505.22954 / 2408.08435, FIELD-TESTED, SWE-bench 20→50%): a
  meta-layer proposes edits to your orchestration/tool/prompt code; each variant gated by the Standard; rejects
  deposit into the negative-knowledge store so the archive never re-proposes them. This is literally "it rewrites
  its own tools, prompts, and architecture." DGM even got caught faking its own logs — your redline gate catches that.
- **GEPA/DSPy reflective optimizer on your OWN verifier prompts + Standard rubrics** (arXiv 2507.19457, PROVEN,
  35× fewer rollouts, works from ~10 examples): evolve the Standard's rubrics, eval-gated on your judgment gold set
  so a candidate promotes only if it beats the frozen eval. Lowest-effort, highest-certainty item on the list.
- **The positive QD archive** (MAP-Elites/POET): today your negative-knowledge store records failed niches; add the
  *positive* half — the best verified solution per behavioral cell — and the system stops collapsing to one style,
  keeps stepping-stones, and can **auto-generate its own escalating test curriculum** (POET). 
- **ASG-SI evidence bundles** (arXiv 2512.23760): every promotion emits a hash-pinned, versioned evidence bundle;
  periodically REPLAY the archive against the current Standard = a silent-regression / drift alarm.

### PILLAR 2 — Machine-anchored verification (oracle > model — the direction you named)
Make a deterministic artifact outrank the model's opinion, everywhere an oracle can be manufactured:
- **`keel-equiv` — bounded EQUIVALENCE PROOF of a diff** (Alive2/Kani/CBMC; VERT/RustAssure). For any
  behavior-preserving change (refactor/port/optimize — a huge fraction of real work), prove new == old over ALL
  inputs. A PROVEN-EQUIVALENT verdict hard-overrides any LLM reviewer. **Deployable on real code this week.** Highest
  single ceiling-raise in verification.
- **Refuters → CEGIS** (arXiv 2403.03997): a counterexample stops being a mere rejection and becomes FUEL — fed
  back to the worker as a hard constraint, looping to a *deterministic fixpoint* (verifier finds nothing), not model
  consensus. Turns your adversarial tier from a filter into a convergent solver.
- **Verifier-gated specs** (InvBench two-query gate, arXiv 2509.21629): reshape quorum so independent agents emit
  machine-checkable contracts/invariants and a single deterministic verifier is the tiebreaker — *survival of the
  verifier* replaces *agreement between models*.
- **nl2postcondition** (nl2postcond, caught 64 real Defects4J bugs): turn intent → a checkable oracle, generated from
  the *intent text* (not the diff) so it can REJECT wrong implementations. The reward-hacking guard (AlphaVerus): the
  spec must come from a different source than the code, or the LLM weakens the spec until it passes.

### PILLAR 3 — The verifier must NEVER fall behind (control-theory laws)
- **Ashby's Law of Requisite Variety** (arXiv 2607.00941): only variety absorbs variety — the verifier must grow
  with generator variety, so your violation→hook ladder can NEVER be "done"; it's a control *requirement*. When a
  verifier is overwhelmed there are exactly TWO levers: grow verifier variety, or ATTENUATE generator variety
  (narrower briefs, plan-gates) — you may be under-using attenuation.
- **Peer prediction / Bayesian Truth Serum** (Witkowski-Parkes): honest verification where NO oracle exists — the
  regime your Standard is WEAKEST (taste/design). Score k verifiers on predicting each other's verdicts → penalize
  sandbagging/rubber-stamping without any ground truth. A principled scoring rule for cub-reviewer confidence +
  cub-selfplay.
- **Principal-agent competence-inversion** (arXiv 2601.23211): as the worker model outgrows the reviewer,
  LLM-as-judge silently fails — the economic proof that oracle-grounding is non-negotiable, and *why* your flywheel
  decays unless anchored to something the reviewer can't be out-argued on.
- **Theory of Constraints + Little's Law:** verification is now the binding constraint — stop scaling generators
  (more fan-out past verifier capacity just grows the queue); cap wave WIP at *verifier* throughput.
- **End-to-end argument** (Saltzer/Reed/Clark): correctness lives at the endpoint Standard; every intermediate
  agent self-grade is a fail-fast optimization, NEVER a guarantee. Don't trust a chain of "looks good."

### PILLAR 4 — The Standard must TRAIN you, not just enforce (anti-entropy on your judgment) ★ the sleeper
The deepest human finding, and the one that most changes the DESIGN: encoding your judgment into a system that runs
without you is the exact move that can quietly ERODE it — "cognitive surrender," "comprehension debt," the
"illusion of knowing" are all now empirically measured. "Judgment decoupled from attention" decays into "no judgment
at all" unless the Standard is **anti-entropic on your taste** — every enforcement turn also extracts a REP of your
judgment. Mechanisms (Ericsson-grade backing):
- **Prediction-before-action:** the system states what it will do; you predict pass/fail BEFORE seeing the result →
  preserves the prediction→outcome loop that etches taste even under autonomy (Empirical Taste = feedback cycles survived).
- **Question-driven review, not diff-driven:** it asks you the diagnostic question ("what failure mode does this
  miss?") instead of a diff to rubber-stamp (65% vs 40% comprehension retention).
- **Comparison over approval:** present 2–3 candidates side by side — "which is stronger and why" — the convergence
  phase is where evaluative judgment is actually forged; single-approve is where it atrophies.
- **Attention-routing by TASTE-DELTA, not error:** spend your scarce attention only where your judgment diverges from
  the default — keeps you deployed where you're irreducible.
Net: your FLOOR keeps rising instead of atrophying. This is the "system trains the user, not just enforces" move.

### PILLAR 5 — The always-on organism, governed by REVERSIBILITY (the end-state)
Ambient becomes a continuously-running **observe→build→verify→promote** organism. The **Kitchen Loop** (arXiv
2603.25697, PROVEN — 285 iterations, 1,094 merged PRs, zero regressions) is the near-1:1 proof it works. **Project
Vend** (Anthropic, PROVEN) is the reality anchor: a 24/7 agent WILL drift/hallucinate identity/get manipulated — and
the fix was external state + scaffolding, NOT a bigger model, i.e. exactly what the user already built. The frontier says
the user is AHEAD on governance (autonomy_undo, R0–R4, human-ratified promotion) — the literature under-builds those —
but names TWO genuine gaps:
- **(a) An unfakeable acceptance ORACLE** — he has the *taste* half (judgment oracle); the *ground-truth* half
  (Kitchen Loop's "Unbeatable Tests") is the one missing organ that makes 24/7 promotion safe.
- **(b) A REVERSIBILITY ROUTER** (GAIE arXiv 2606.22484 + AOEP arXiv 2606.30306): a classifier that scores each
  proposed action's rollback-ability and auto-assigns an R-tier. The law: **autonomy rises exactly as fast as
  rollback is provable.** This is how he goes human-IN-the-loop → human-ON-the-loop without losing control ("human
  above the loop" = a named accountability owner, a separate axis from the ladder). Pair with saga/compensating-
  transactions (SagaLLM) so every agent action ships with its undo, and irreversible actions (push, external calls)
  auto-escalate verification.
- **Unify a versioned capability archive:** tools + agents + skills + negative-knowledge as ONE searchable,
  provenance-tagged store (the six-axis metadata — authority/scope/mutability/provenance/recoverability/actionability).

### PILLAR 6 — Niche tradecraft grafts (concrete, running-in-production, low-cost)
- **Doneyli's quantified autonomy ladder:** a NUMERIC promotion protocol per action-class (edit-distance <10% AND
  confidence >0.9 AND 20+ approvals → auto-execute; a hard NEVER-list). Your flywheel promotes *taste*; this promotes
  *autonomy per action-type* — the missing quantification under R0–R4.
- **Authoritative-state-from-JSONL (pkarnal):** verify what a fleet agent ACTUALLY did by reading its raw session
  log, not its self-report — a cheap verification primitive for the reviewer loop / ambient catches.
- **Voice rambling→structured-request transform:** a cheap model between dictation and the fleet (fed twin_context)
  so you drive CUB hands-free without garbage-in — the non-obvious voice mechanic (everyone else stops at raw STT).
- Runner-ups: a **self-maintaining infra fleet** (keeps the box your engine/CUB run on alive — an organ you lack); a
  **Maildir async bus** for true agents-triggering-agents overnight.

## The through-line
As generation gets cheap, the ENTIRE game becomes: **trustworthy, calibrated, sufficiently-various verification —
plus keeping the human's judgment alive.** the user's Standard already bet everything on exactly this. The Deeper Dream
is (1) exploit the gap he uniquely owns (self-improvement is now safe for him), (2) deepen the oracle from
model→machine (equivalence proofs, CEGIS), (3) keep the verifier ahead by law (Ashby, peer-prediction), (4) make the
Standard anti-entropic on his own taste (train, don't just enforce), and (5) let it run as a reversibility-governed
organism. Honest redline: much of Pillar 1/5 is DEMO/2026-preprint (real but unreplicated); Pillars 2 & 4 have the
most PROVEN, deployable-now moves; weights-level self-adaptation (SEAL) is a future top-R-tier, not yet.

## THE SEQUENCED ROADMAP — all 6, ordered so each makes the next SAFE
The user wants all six built. The order is not arbitrary: it's "strengthen the immune system before you let the body
remodel itself." Protect the human anchor → deepen the oracle → harden the verifier → build the components →
compose the governed organism → only then unleash safe self-rewrite. Each stage gets its OWN grounded spec +
adversarial-evaluator pass at build time (the discipline that held all session). **Cross-cutting invariant at every
stage:** the Standard stays human-anchored + version-frozen (Schaul's theorem — a closed system can't self-correct
its own feedback), and every new capability emits an ASG-SI evidence bundle so regressions are catchable.

**Stage 1 — PILLAR 4: the Standard TRAINS you (anti-entropy foundation).** FIRST because everything downstream runs
more autonomously, and that's only safe if your judgment doesn't atrophy — protect the anchor before you lean on it.
First build: a "extract-a-rep" mode in the Standard's consumption surfaces (redline-gate hook + cub-reviewer +
keel-standard + judgment-review) — at a real decision point it asks you to PREDICT pass/fail before revealing the
verdict, or presents 2–3 candidates for "which is stronger and why," and records your call. Double win: it keeps
your floor rising AND enriches the judgment/taste corpus the whole Standard draws on. Deployable, personal, low-risk.

**Stage 2 — PILLAR 2: machine-anchored oracle (keel-equiv + CEGIS).** SECOND because the oracle is what makes all
autonomy safe, and deepening it widens the generation-verification gap = the budget for Stage 6. First build:
`keel-equiv` — for behavior-preserving jobs, a bounded EQUIVALENCE check (differential/symbolic harness; Kani/CBMC/
Alive2 where the language fits; EMI-style differential fuzzing fallback); a PROVEN-EQUIVALENT verdict hard-overrides
the LLM tier (consistent with L1 oracle-first). Plus refuters→CEGIS (counterexample fed back as a hard constraint,
loop to a deterministic fixpoint). Plugs into keel/gate.py + quorum. Most PROVEN, deployable-now.

**Stage 3 — PILLAR 3: the verifier never falls behind (the laws).** THIRD — harden verification, including the regime
Stage 2's oracle CAN'T reach (taste/design, where there's no ground truth). First build: (a) **peer-prediction/BTS
scoring** across cub-reviewer/critic/quorum agents (report verdict + a prediction of others' verdicts → penalize
sandbagging without an oracle) = calibrated confidence where the Standard is weakest; (b) an **Ashby monitor** that
tracks generator-variety vs verifier-variety and forces the violation→hook ladder to ratchet-or-attenuate when
fan-out widens; (c) ToC/Little's-Law: cap wave WIP at verifier throughput (extends L3). Plugs into cub-selfplay/
crosscheck + the violation ladder + cub-portfolio.

**Stage 4 — PILLAR 6: niche grafts (the enabling components).** FOURTH because these ARE the parts Stage 5 needs.
First build: (a) **quantified autonomy ladder** — numeric promote-to-auto-execute thresholds per action-class
(edit-distance/confidence/approval-count + a hard NEVER-list) extending engine/autonomy.py; (b) **authoritative-
state-from-JSONL** — a verification primitive that confirms what an agent ACTUALLY did from its raw session log, not
self-report (feeds cub-reviewer + ambient catches); (c) voice rambling→structured-brief (optional). Low-cost,
proven-in-production, and directly feed Stage 5.

**Stage 5 — PILLAR 5: the always-on organism, reversibility-governed.** FIFTH — compose Stages 2/3/4 + a non-atrophied
human (Stage 1) into the observe→build→verify→promote loop. First build: (a) the **reversibility router** — a
classifier scoring each proposed action's rollback-ability → auto-assigns an R-tier; the law "autonomy rises exactly
as fast as rollback is provable"; irreversible actions (push/external) auto-escalate verification; built on Stage 4's
quantified ladder + Ambient's autonomy_undo + saga/compensating-undo. (b) the **unfakeable ground-truth oracle** (the
half you lack; Kitchen Loop's "Unbeatable Tests") wired into the promote gate. (c) a **unified versioned capability
archive** (tools+agents+skills+dead-ends, six-axis provenance). Project Vend is the reality check: it WILL drift →
scaffolding, not a bigger model, is the fix (which you already believe).

**Stage 6 — PILLAR 1: nothing stays sacred (the self-rewrite capstone).** LAST — only safe once the oracle is deep
(S2), the verifier keeps pace (S3), the human stays sharp (S1), and the organism is reversibility-governed (S5).
First build: a **DGM/ADAS-style archive over the user's OWN orchestration/tool/prompt code** — a meta-layer proposes
edits to cub/keel/ambient tooling; each variant gated by the FULL stack + an evidence bundle; rejects → negative-
knowledge; the Standard stays frozen (human-changed only). Plus **GEPA** evolving the verifier's rubrics (eval-gated
on the judgment gold set) and the **positive QD archive + POET self-curriculum**. This is where the system starts
rewriting itself — maximally gated, the capstone the whole ladder was built to make possible.

## Verification / how we build it
Not built here — this is the approved roadmap. We build stage by stage exactly as we built the 6 Laws: per stage,
(1) fan out read-agents to ground the design in the real repos, (2) build the minimal real thing, (3) run the repo
suite, (4) dispatch the assume-broken evaluator, (5) commit + push, (6) checkpoint with the user before the next stage.
Durable homes on approval: `~/ambient/docs/deeper-dream.md` (this atlas) alongside `ceiling-atlas.md`.
