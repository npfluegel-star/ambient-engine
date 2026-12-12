# Stage A — review guide (Outward-facing Ambient: real-world money-agents)

**Review branch:** `feature/realworld-stage-a` (tip `b41ce6c`).
**Base:** `main` at merge-base `9ce8007`. **12 commits, 49 files, +9518 / −30** — Pillars 1+2+3 (sim) plus the
experiment connector-wall (Pillar 1) and model-economy (Pillar 4).
**Status:** branch-only, **UNMERGED**, never pushed. Merge to `main` is your call.

```
git checkout feature/realworld-stage-a
git log --reverse --oneline main..feature/realworld-stage-a     # the 8 commits below
git diff main..feature/realworld-stage-a                        # the whole diff
cd brain && uv run pytest -q                                    # full suite (see result at bottom)
```

## What this is
The spine you asked to trust before any real dollar: **the Wall (context isolation) + the load-bearing Brace
(threat-model guards wired into the real outward chokepoint) + a money-making "lens" framework proven end-to-end
in simulation.** Nothing outward ever fires; every lens action is recorded-not-executed and gated by the brace.

## The 8 commits, grouped

### Pillar 1 — the Wall (`8108fa3`)
Per-context data-dir + keychain isolation (`AMBIENT_CONTEXT`). A named context gets its own
`…/Ambient/contexts/<ctx>/` sqlite + `ambient.<ctx>` keychain namespace; the default (work-tenant) context stays
byte-identical. Files: `config.py`, `enrich/tokens.py`, `tests/test_context_wall.py`.

### Pillar 2 — the Brace (`0b79e3d`)
Eight independently-verified guards composed into `reversibility.route()` as a most-conservative-wins fold
(**freeze → taint → identity → recipient → money → rate**), plus the checkpoint money/counterparty axes and the
`register_compensator` no-token fix. `is_outward()` is **fail-closed** (a positive internal allowlist; anything
else is treated as outward and must clear every axis or `approve_before`). `approve_before` for an outward action
is durably **held** in the approval queue (token-release only). Files: `engine/{reversibility,taint,identity_guard,
money_guard,checkpoint}.py`, `store/{money_ledger,recipient_allowlist,rate_limit,approval_queue,actuator_freeze}.py`,
`mcp/server.py`, + tests (`test_brace_end_to_end.py` is the end-to-end proof).

### Pillar 3 — the lens framework, sim-first (`beacc70`, `8b5310c`, `e7b6b62`, `08d1a20`, `92a8d3f`, `0e095aa`)
- **Sim recorder** (`beacc70`→`8b5310c`→`e7b6b62`): a record-only actuator with no `RealActuator` class anywhere;
  every lens-supplied input coerced by exact-type at a boundary; coverage is a fuzz test **generated from
  `inspect.signature`** so a forgotten/added parameter auto-fails. (Took 6 build cycles — see verification below.)
- **Context-isolation wall** (`08d1a20`): each lens runs in its own `AMBIENT_CONTEXT`, so real allowlists are
  *physically unaddressable* → `route()` returns `approve_before` by construction. Lens actions route through the
  real brace chokepoint, not a parallel recorder. Files: `lens/{sim,market,ledger,context}.py`.
- **Independent revenue verifier** (`92a8d3f`): a lens can't self-credit — counted revenue comes solely from the
  sim-market tick; the claimed amount is audit-only (a claimed $1,000,000 credits $161.92). Shared `mode`/`episode_id`
  schema for future sim↔real calibration; `kind=="lens" ⟹ authority=="sim"` store invariant. Files: `lens/revenue.py`,
  `store/capability.py`.
- **Seed lenses + end-to-end run** (`0e095aa`): content/affiliate, micro-SaaS, freelance-gig driven through the
  run-DAG + brace + tournament + evolve. Whole-run red-team: a spy real-actuator is **never** called even with
  `route()` forced to `auto`; default context byte-identical. Files: `lens/{lenses,run}.py`.

### Pillar 1 (experiment connector-wall) + Pillar 4 (model economy) — `f105282`, `ccdee65`, `d2b0441`, `b41ce6c`
Built in the experiment sandbox; *may* touch real infra but the work tenant stays dark and spend is bounded.
- **Connector wall** (`b41ce6c`, `store/connector_allowlist.py`): a positive **neutral allowlist**
  `{vercel, canva, terradev, context7, spotify, ambient}` + default-deny, as a frozenset code constant (can't
  self-widen). In a non-default (experiment/lens) context, every work-tenant or unknown connector is blocked
  fail-closed; the default context is unrestricted. A critic caught + I removed an over-inclusion — `chrome`
  (browses to authenticated Affinity/Gmail/M365 web apps → a real work-tenant bypass), `obsidian`, `airtable`.
- **Model economy** (`f105282`/`ccdee65`/`d2b0441`, `llm/{route,pricing,cost_gate,gateway}.py`,
  `store/cost_ledger.py`): difficulty→tier router (reuses `substance.size` + `checkpoint.classify`, GET-only gateway
  probe, no paid call), a context-scoped per-tier cost ledger with a fail-closed spend gate, and gateway wiring + a
  hard-capped fail-closed live smoke (the one sanctioned real touch — ran live against the key-blocked gateway and
  degraded gracefully with zero spend).
- **The one thing that needs YOU** — [`PILLAR1-CONNECTOR-ENFORCEMENT.md`](PILLAR1-CONNECTOR-ENFORCEMENT.md): the code
  gate can't fully enforce the wall (MCP connectors are invoked at the claude.ai *session* layer, not the Python
  brain). The binding half is your config: how experiment sessions launch + which connectors mount; a *separate*
  non-work experiment identity for vercel/canva/terradev; a terradev spend cap; chrome only on an isolated
  no-work-login profile. The llm-gateway is also key-blocked (no live model routing until keys land in `.env`).

## How it was verified (why to trust it)
Every guard was built by one agent and **independently red-teamed by a separate critic** (generator≠evaluator).
The critics found **real vulnerabilities the builders' own passing tests missed** — and each was fixed and
re-verified:
- Pillar 2: money-ledger TOCTOU, identity name-impersonation, rate-limiter backwards-clock fail-open, taint
  malformed-input bypass; then two integration-level fails — **decorative wiring** (route consulted no guard) and a
  **fail-open outward classifier** (a denylist-by-verb let `update_crm` acting-as-owner reach `auto`).
- Pillar 3 sim recorder: **5 escalating exfil vectors** where an attacker-controlled object in a lens's action ran
  code during a "record-only" step (`repr` → metaclass `.__name__` → `json.dumps` introspection → `str`/sqlite
  `__conform__` → control params). Closed definitively by the exact-type boundary + generated coverage.

11 fundamental dead-ends are recorded in Ambient's store so these mistakes can't recur.

## Documented residuals (non-exploitable; candidate follow-ups)
- Brace: the 8-class internal allowlist is a maintenance contract (expand one named class at a time, never a verb
  pattern); a released hold has no auto-executor yet (still gated by the human-curated actuator allowlist).
- Revenue verifier: the `independent` flag is caller-assertable, but can't inflate the amount (amount is sim-ledger
  only). Follow-up: have the verifier code set that flag.
- Lens harness: `open_lens_store`/`open_run_store` don't `try/finally`-restore `AMBIENT_CONTEXT` (never points *at*
  default — not a work-tenant leak). Follow-up: restore it.

## What is NOT in this branch (and why)
- **Item-42 `lens/registry.py`** (a `register_lens`/`attempt` convenience wrapper) was built and critic-verified in
  isolation but is **superseded for what's used**: the seed-lenses capstone registers lenses via
  `capability.register(kind="lens")` directly, and the `kind=="lens" ⟹ authority=="sim"` invariant IS in the line
  (`store/capability.py`). The wrapper's `register_lens`/`attempt` API isn't wired into anything.
- **NOT in the line — the goal_inbox token-gated `lens` SOURCE** (an item-42 / Pillar-3-plan piece: letting a lens
  *propose a goal*). `store/goal_inbox.py` `SOURCES` is unchanged on this branch; that one-line additive change exists
  only in item-42's uncommitted worktree. **No verified code depends on it** — the end-to-end run drives `SEED_LENSES`
  directly, not via goal-sourcing — so its absence doesn't weaken anything here, but if you want lens-as-goal-source
  later it's a deliberate follow-up, not something already merged in.
- The ~11 earlier `worktree-agent-*` per-guard branches are **superseded** by the assembled Pillar-2 brace commit.
- **REAL mode** is a deliberate raising stub — no real outward path exists to review. That's Stage B.

## Next (all need your call)
1. Merge/land decision on this branch.
2. Pillar 1 connector-set binding (needs input: which connectors an experiment session mounts; how sessions launch).
3. Pillar 4 (model economy — token downsizing).
4. Stage B (first real dollar) via the human-gated autonomy ramp: sim → shadow → watch-live → approve → earn.

## Full-suite result on the consolidated tip
`uv run pytest -q` from `brain/` on `feature/realworld-stage-a` (`b41ce6c`): **1686 passed, 1 skipped** (the 1 skip
is a pre-existing, unrelated sqlcipher env skip). The whole 12-commit stack — Pillars 1+2+3 (sim) + the connector-wall
+ the model-economy — green as one unit; no individual build agent verified all 12 commits together.
