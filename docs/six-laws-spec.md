# The 6 Laws → applied to the user's builds: a grounded spec for the Standard's next maturation

## Context
The user asked to dream + spec what the 6 convergent frontier laws (from the Ceiling Atlas research sweep)
would actually look like wired into HIS system — cub, keel, quorum, Ambient, mockingbird, Claude Code —
"all 6 are necessary." Three read-agents mapped the real code. The load-bearing discovery: **these are not
6 separate features. They are the maturation of the ONE system already seamed together by "The Standard"**
(the floor+ceiling CLI `~/ambient/bin/standard` that cub's reviewer and keel's gate already call).
The laws fuse: LAW 1 (oracles) and LAW 2 (independent judges) are the SAME move — cub's own
`cub-verify-loop/SKILL.md:8` already says "two Claude passes that agree are not independent evidence; only a
method that touches the world outside Claude is machine-anchored." LAW 3 sharpens the ceiling that already
exists. LAW 4 is one new inline gate. LAW 5+6 extend Ambient's existing capture→promote spine. Nothing here
is greenfield; every law attaches to a named seam.

Durable home on approval: `~/ambient/docs/ceiling-atlas.md` (the research) + `~/ambient/docs/six-laws-spec.md`
(this). Both currently only in the plan file.

Honest correction from the mapping: my earlier KV-cache-torching worry is **falsified for Ambient** — all
recall/redline/ceiling context is returned as MCP tool RESULTS (tail), hooks inject only static strings, no
recalled-memory-in-prefix path exists. So LAW 5 is NOT an Ambient bug-fix; it's (a) a discipline for the
loops the user BUILDS, and (b) a negative-knowledge surface. Kept honest below.

---

## LAW 1 + 2 (fused) — Oracle-grounded, independence-hardened verdicts
**Principle:** manufacture a deterministic oracle wherever one can exist; make it the FRONT-LINE verdict and
LLM judgment the fallback. Independence comes from *method diversity* (a check that touches the world), not
from a second model of the same family (self-preference inflates a model's own outputs ~10%; a same-family
reference-free judge sits in a false-positive basin an optimizer reward-hacks).

**What already exists (strong):**
- keel `keel/property.py:68 fuzz_refute` — TRUE differential + metamorphic oracles vs a *signed reference*;
  `keel/formal.py`/`proof.py` proof-carrying; `keel/mutation.py:59 has_teeth` gates toothless checks.
- quorum `judge.py:39 judge_consensus` — LLM writes the probe, **pytest renders the verdict** (oracle-first).
- quorum `differential.py` — agreement-as-oracle, but **model-vs-model only** (a shared blind spot passes).
- cub `cub-verify-loop/SKILL.md:43-77` — machine-anchored methods (numeric sweep / re-derivation / real
  data); CLI *rejects* a machine-anchored claim lacking executed evidence.

**The build (how it functions):**
1. **Oracle-first ordering, enforced.** In keel `gate.py` the deterministic oracles (Phases 1–2b) already
   run before the Phase-3 Standard. Make that a hard invariant: **a deterministic oracle verdict can NEVER
   be overridden by the LLM Standard** — mirror the `binary_eval` subordination (`quorum/verdict.py:97`,
   which is explicitly additive/never-overrides). Concretely: if any Phase 1–2b oracle FAILs, short-circuit
   to `grounded_fail`/`refuted` and never even read `.keel/standard.json`.
2. **Wire the reference/property oracle into quorum's differential TRUNK.** Today `keel/property.py`'s
   reference oracle is only reachable via the pure-function leaf (`quorum/leaf.py:26 prove_pure`), not the
   differential path. Add a step in quorum's differential flow: when a signed reference / golden / invariant
   exists, cross-execute the N re-derivations against THAT, not just against each other — so consensus can't
   certify a shared hallucination. This closes quorum's one blind spot.
3. **The Standard itself gains an oracle tier.** Ambient's `engine/redline.py` + `ceiling.py` print PATTERNS
   a consumer LLM judges. Add a third deterministic slice to `ambient standard`: **objective floor checks**
   that need no judgment — e.g. "claims 'it works' but no test file changed in the diff" (the redline the user
   hits most), "'done' with a TODO/placeholder still in the diff", "net LOC deleted from tests." These are
   grep/AST-level, printed under a `## FLOOR (objective) — auto-fail` header, and keel's `_standard_gate`
   can evaluate THEM deterministically (no subagent needed) while the taste patterns still route to the LLM.
4. **Independence hardening (LAW 2), within the no-API-key constraint, in priority order:**
   a. **Method-anchor first** (the real fix): every high-stakes verdict must cite ≥1 machine-anchored check
      (test/diff/re-derivation), not just LLM opinion — cub already enforces this; extend the same rule to
      keel's Standard subagent (`agents/keel-standard.md`) and cub's Standard axis: a `pass` must name the
      executed evidence, else it's `insufficient`, not `pass`.
   b. **Self-refutation turn** (cheap, universal): after any LLM evaluator/critic emits a verdict, one more
      turn on its OWN output: "prove this verdict is spurious." Anthropic's security team's exact move. Add
      to cub-critic and keel-standard and the Ambient redline self-check.
   c. **Tier diversity** (weak, one-line): flip cub-critic to `model: opus` (`cub/agents/cub-critic.md:5`)
      so the adversarial gate is a different tier than the sonnet worker/reviewer. Real but minor.
   d. **De-bias the reward pipeline:** `overseer/reward.py:38` uses `reviewer_confidence` as a feature and
      the same sonnet reviewer surfaces+grades captures. Drop or down-weight `reviewer_confidence`, and
      **stratify capture sampling** to oversample near-misses/edge cases (the RLHF sampling-bias fix) so the
      reward model isn't trained on a self-preferring sample.

**Composes into the Standard:** the Standard becomes a 3-tier verdict everywhere it's consumed — objective
floor (deterministic) → machine-anchored method → taste/ceiling (LLM, self-refuted). Same tiering in keel's
gate, cub's reviewer axis, and Ambient's redline gate. One discipline, three surfaces.

**Redline:** cross-provider judging is genuinely unavailable (ToS/no-key) — do NOT pretend tier-diversity
equals it; the honest substitute is method-anchoring, which the code already treats as primary. Wiring local
Ollama/qwen as a judge is net-new (no HTTP client in cub) — park it unless method-anchoring proves insufficient.

---

## LAW 3 — Single writer; asymmetric fan-out (parallelize reads, linearize dependent writes)
**Principle:** default single-threaded; justify each split as either relieving context degradation or a
genuinely-independent parallel READ. Every handoff only loses information (Data Processing Inequality).
Fan out reads wide; keep dependent writes/decisions on one writer.

**What already exists:** cub fan-out is a **fixed `max_concurrency: 3`** over a DAG-dependency ready set
(`cub-portfolio/SKILL.md:16`, `cub-program-orchestrator/SKILL.md:21`) — no read/write sensitivity. The
Ambient ceiling nudge (`engine/ceiling.py`, gap 0.231) currently says only "fan out wider." The only
read/write notion anywhere is a connector-permission guard (`cub-worker.md:30`), unrelated to scheduling.

**The build (how it functions):**
1. **Tag work items read-vs-write.** In cub's framer/DAG (`portfolio-next`), classify each ready task as
   `read` (research, audit, inventory, non-mutating analysis) or `write` (mutates shared artifacts/decisions).
   Cheap heuristic + the framer's own label.
2. **Asymmetric scheduler.** Replace the single `max_concurrency` cap with two: `read_concurrency` (wide, e.g.
   8–12) and `write_concurrency` (1 for tasks touching a shared contract; N only for provably-independent
   files). The invariant becomes Ralph's: hundreds of readers, one writer per shared contract. Serialize a
   write wave whenever two tasks mutate the same file/type/schema/public API (Amp's "serialize only on
   shared-contract mutation").
3. **Reframe the ceiling nudge.** Update `engine/ceiling.py`'s `subagent-fan-out` move text: not "fan out
   wider" but "fan out the READS wide; keep the dependent writes single-threaded." So the Standard's ceiling
   stops nudging the user (or an agent) into the fragmentation trap.

**Composes into the Standard:** the ceiling lens graduates from a blunt "go wider" to the *correct* frontier
rule. cub's scheduler and the Standard's ceiling now agree on one law.

**Redline:** the win is real but bounded — cub's tasks are often already DAG-sequenced, so the gain shows up
mainly on wide read-heavy waves (audits, migrations, the research sweeps this very session used). Don't
over-claim on write-heavy programs. Keep `max_concurrency` honest: log what got serialized and why.

---

## LAW 4 — Inline backpressure at the edit boundary
**Principle:** the cheapest check goes FIRST, inline, so a broken edit never enters context (SWE-agent's
most-cited ablation, ~3pts; Cursor's shadow-workspace).

**What already exists:** all the user's gates fire AFTER work (keel at Stop, cub evaluators pre-commit). Ambient's
hook pattern (`deploy/*-hook.py`, fail-open, stdin→JSON) is the exact vehicle. No inline edit gate today.

**The build (how it functions):** a new **PostToolUse hook on Edit/Write/MultiEdit**,
`deploy/edit-guardrail-hook.py`, that: reads the edited file path from the tool payload → runs a fast,
language-appropriate parse/typecheck (`python -m py_compile` / `ruff --select E9` for py; `tsc --noEmit`
or `node --check` for js/ts; `bash -n`; etc.) → if it fails, returns `{"decision":"block","reason": <the
exact error + file:line>}` so the model fixes it *before* the broken state is in history. Fail-open on any
unknown filetype or tooling error (never block spuriously). Installer `deploy/install-edit-guardrail.sh`
following the existing idempotent settings.json pattern.

**Composes into the Standard:** this is the Standard's FLOOR enforced at the edit boundary instead of only at
"done" — the same floor (don't ship broken), moved earlier. It makes the whole loop cheaper: fewer broken
states for the downstream oracle/Standard gates to catch.

**Redline:** must be genuinely fast (<~1s) or it taxes every edit — scope to compile/parse, not full tests.
Fail-open is mandatory (a typecheck-tool-missing must NOT block). Risk: over-blocking on intentional WIP; gate
to syntax/parse errors only, not lint opinions.

---

## LAW 5 — Context is a managed budget; persist learning to disk (negative-knowledge log)
**Principle:** own the token lifecycle; keep a durable record of what FAILED and why so fresh agents don't
re-attempt dead ends. (KV-cache prefix stability = a discipline for hand-rolled loops, not an Ambient fix —
Ambient is already cache-clean.)

**What already exists:** negative signal is scattered — `drive_episodes` (redline/rebuild/pivot,
`store/episodes.py`), `judgments.rejected`, `decisions.was_right`. No single reusable "what-failed-and-why"
surface keyed for an agent to query mid-build.

**The build (how it functions):**
1. **A negative-knowledge store + MCP tool.** Add `store/deadends.py` (append-only: `task_signature`,
   `approach`, `why_failed`, `ts`) and an MCP tool `dead_ends(task)` (server.py) that returns the failed
   approaches relevant to the current work — so a worker/orchestrator queries "what's already been tried and
   why it failed" before choosing an approach. Populated from two sources: (a) keel/cub verdicts that hit
   `refuted`/`grounded_fail` (auto), (b) the Anthropic case-study pattern — a per-run `CHANGELOG.md` the agent
   maintains (failed approaches + WHY), which a Stop/PostCompact hook harvests into the store.
2. **PostCompact re-injection hook** (`deploy/postcompact-hook.py`): after a compaction, re-append the 2–3
   catastrophic-to-forget constraints (the active spec's invariants + any open dead-ends) as
   `additionalContext` — plugging the "instruction drift after compaction" leak. Tiny payload only.
3. **KV-cache discipline as a BUILD rule, not a fix:** document (and have the Standard's ceiling check) that
   any custom agent loop the user builds (mockingbird runs, cub headless loops) keeps an immutable prefix +
   mutable tail, append-only, no timestamp-in-prefix. It's a ceiling nudge, not a code change to Ambient.

**Composes into the Standard:** dead-ends become part of what the Standard KNOWS — the ceiling can nudge "you're
re-attempting a logged dead-end" and the redline floor can cite "this approach already failed for reason X."
Negative knowledge joins positive judgment in the one memory.

**Redline:** the dead-end log must record WHY (fundamental vs incidental) or it's noise that wrongly blocks
valid retries — enforce a `why_failed` non-null. Don't over-harvest; only `refuted`/human-confirmed failures.

---

## LAW 6 — Promote recurring violations to harness-enforced hooks
**Principle:** a soft rule the model keeps violating under context pressure is a HOOK waiting to be born.
The promotion ladder observation→memory→CLAUDE.md→**hook** — only the last is deterministic.

**What already exists:** the perfect template — `friction_candidates` (count × automatability `score`, a
`want_it` human verdict, a `want_rate` precision signal; `store/friction.py`). `drive_episodes.flagged`
(`episodes.py:38`) already records when a turn fired the redline ⚠ marker. But **no per-principle
re-violation counter exists** (confirmed: net-new). `redline-gate-hook.py` has **no installer yet** — the
natural attach point. The autonomy ladder (`engine/autonomy.py`, rungs 0–3, undo-penalty) exists to gate
promotions.

**The build (how it functions):**
1. **A re-violation counter.** New `store/violations.py`: increment per `(principle_id)` each time the redline
   gate fires AND the session shipped anyway (i.e. The user's floor was crossed despite the nudge). Source: the
   existing `drive_episodes.flagged` + whether the flagged output was later corrected/redlined by the user.
2. **A promotion detector** (mirror `engine/friction.py`): when a principle's re-violation count crosses a
   threshold with a high enough "the user actually cares" rate, surface it as a **hook candidate** —
   "principle `feedback-verify-before-commit` was violated N times; promote to a deterministic PostToolUse/Stop
   hook?" — exactly like a friction candidate, human-gated by a `want_it` verdict.
3. **Auto-generate the hook** on approval: for a mechanizable principle (the `SIGNATURE_TO_MEMORY` map in
   `drive/labels.py:27` tells which principle ↔ which behavior), emit a `deploy/<principle>-hook.py` from a
   template + its installer, gated behind the autonomy rung (R2 propose+show, never auto-ship without the user).
4. **Give `redline-gate-hook.py` its installer** as the first citizen of this system.

**Composes into the Standard:** this is the Standard *ratcheting itself* — the floor patterns that keep getting
crossed graduate from advisory (a nudge the model can ignore) to enforced (a hook the harness runs regardless).
The Standard stops being only a reminder and grows teeth, one recurring violation at a time.

**Redline:** over-hooking makes the harness rigid/brittle — gate every promotion behind the user's `want_it`
verdict and the autonomy undo-penalty, never auto-ship. Only mechanizable principles qualify (a taste call
can't become a deterministic hook); the detector must refuse to promote non-mechanizable ones.

---

## The unifying architecture (why all 6 = one system)
The Standard already has three organs: the **floor** (redline), the **ceiling** (go-bigger), and the shared
**CLI/gate** that cub and keel consume. The 6 laws mature each organ:
- **Floor** gains an objective/deterministic tier (LAW 1) + edit-boundary enforcement (LAW 4) + self-ratcheting
  teeth (LAW 6).
- **Ceiling** gains the correct fan-out law (LAW 3) + dead-end awareness (LAW 5).
- **Verdict method** everywhere gains oracle-first + method-anchored independence + self-refutation (LAW 1+2).
The loop becomes: edit → inline floor (L4) → oracle-first verdict (L1) → self-refuted independent judge (L2) →
ceiling checks fan-out + dead-ends (L3+L5) → recurring floor-crossings promote to hooks (L6) → the system is
stricter next time. The user stays the floor+taste; the system reaches for the frontier.

## Proposed sequencing (each its own build + evaluator pass + commit)
1. **LAW 4** (edit-guardrail hook) — smallest, self-contained, immediate daily value, proves the pattern.
2. **LAW 1+2** (oracle-first invariant + method-anchor + self-refutation + reward de-bias) — the moat upgrade;
   touches keel/quorum/cub/ambient, biggest correctness lift.
3. **LAW 6** (violation→hook ladder) — extends friction spine; makes the Standard self-ratcheting.
4. **LAW 5** (dead-ends store + PostCompact) — negative-knowledge memory.
5. **LAW 3** (asymmetric fan-out) — scheduler + ceiling reframe.
Each: build in isolation, run the repo's suite, dispatch cub:cub-critic (assume-broken), commit on a branch.
Not today — this is the spec; the user approves scope/sequence first.

## Verification (per law, when built)
- L4: hook blocks a syntactically-broken edit (returns the error), fail-opens on unknown filetype, <1s.
- L1+2: an oracle FAIL can't be overridden by a Standard pass (test); a Standard `pass` without executed
  evidence downgrades to `insufficient`; reward rows no longer carry `reviewer_confidence`.
- L6: a principle crossed N times surfaces a hook candidate; approval emits an installable hook; nothing
  auto-ships.
- L5: `dead_ends(task)` returns prior failed approaches with non-null `why`; PostCompact re-injects invariants.
- L3: a read-heavy wave fans wider than a write wave; two same-file writes serialize; ceiling text updated.
- Every law: the relevant repo suite stays green; evaluator (assume-broken) pass; honest redline preserved.
