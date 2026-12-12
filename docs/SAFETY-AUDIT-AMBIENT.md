# Safety Audit — Ambient ↔ Hermes Dispatch Seam

**Date:** 2026-07-08
**Auditor:** Claude (read-only audit; Read + Bash only, no external writes)
**Question:** Could the last-24h Ambient↔Hermes code inadvertently write to external systems before controlled autonomy is locked down?

---

## Executive Summary

**Bottom line: the audited Ambient code does not itself write to any external system, and the one external-write function it contains (`send_message` → Telegram/Discord/Slack) is dead code — defined but never called.** The live dispatch path only shells out to `hermes kanban create`, which creates a task on a **local** SQLite board.

**However, the seam hands off autonomy to Hermes, and that is where the real risk lives.** A dispatched kanban task is created as **ready/claimable** (no `--initial-status blocked`), assigned to the `default` profile (a qwen agent with tool access). If a Hermes kanban dispatcher/daemon is running, that worker executes the task body — which contains `suggested_prompt` text derived from ingested, attacker-influenceable content (contact names, meeting titles, email subjects). At that point the worker — not Ambient — can reach whatever its toolset allows (email, messaging, CRM). **Ambient's "internal-only" autonomy ceiling is not consulted on this path at all.**

**Current live state is SAFE by configuration, not by design:**
- `hermes_dispatch` is **absent from the live config → defaults to `False`**. Dispatch is OFF.
- **No `hermes kanban dispatch`/`daemon` process is running**, so even a created task would not auto-execute.
- The manual CLI dispatch path is **broken** (`dispatcher.run` does not exist) — an accidental safety net.

Both the config flag and the absence of a Hermes dispatcher must hold to stay safe. Neither is a hard guardrail; both are flip-of-a-switch away.

---

## What Changed in the Last 24h

`git log --since="24 hours ago"` returned **no commits** — all this work is **uncommitted/untracked** in the working tree (last commit `5cc29b3`, "The Corner", is the pivot).

**New files in `brain/ambient/hermes/` (all created Jul 8):**
- `__init__.py` — one-line package marker.
- `client.py` — subprocess wrapper around the `hermes` CLI (kanban / send / webhook).
- `dispatcher.py` — catch → kanban bridge.

**Modified (working-tree, uncommitted):**
- `brain/ambient/__main__.py` — brain-loop dispatch timer (~line 193) + `hermes-dispatch` CLI subcommand (line 346) + config flags (line 334).
- `brain/ambient/config.py` — `hermes_dispatch` / `hermes_dispatch_interval` fields.
- Plus `engine/learn.py`, `engine/triggers.py`, `store/entities.py`, and 10 test files (not Hermes-related; not audited here).

**Other new files (last 24h):** `TASK.md` (repo root), `docs/CATCH-REDESIGN.md`, `docs/TRIPLE-COUPLING-BRAINSTORM.md`.

**Note on scope:** `brain/ambient/surface/api.py` is dated **Jul 1** and is **not** part of the 24h Hermes work. It is reviewed below per the request, but it predates this change.

---

## Per-File Risk Assessment

### 1. `brain/ambient/hermes/client.py` — **MEDIUM (loaded gun, mostly unused)**

Thin `subprocess.run` wrapper around the `hermes` CLI (installed at `~/.local/bin/hermes`). All calls are local subprocess spawns with `cwd=~/ambient/brain`, capture output, 10–30s timeout.

| Function | External reach | Called by dispatch path? |
|---|---|---|
| `kanban_create` (L35) | `hermes kanban create` → **local** SQLite board (`kanban.db`). Task is inert until a worker claims it. | **Yes** |
| `send_message` (L71) | `hermes send -t telegram` → **sends a real external message** (Telegram/Discord/Slack/Signal) using gateway credentials in `~/.hermes/.env`. **This is a genuine external write.** | **No — dead code.** Grep shows zero callers. |
| `webhook_subscribe` (L80) | `hermes webhook subscribe` → registers a webhook route (local config). | **No — dead code.** |

- **External systems reachable:** subprocess → `hermes` CLI. Through it: local kanban DB (live path); Telegram/Discord/Slack/Signal (via `send_message`, currently uncalled); webhook registration (currently uncalled).
- **Could it write to CRM/email/Notion/Airtable/shared systems?** Not directly. `send_message` can push to messaging platforms other people see — but nothing calls it. It is a loaded gun sitting in the codebase.
- **Risk:** the existence of `send_message`/`webhook_subscribe` means a future one-line change (or an LLM editing the dispatcher) could wire an external send with no new review. Recommend gating or removing until controlled autonomy ships.

### 2. `brain/ambient/hermes/dispatcher.py` — **HIGH (this is the autonomy hand-off)**

Reads `new` catches from local SQLite, filters to `DISPATCHABLE_TRIGGERS` (`meeting_prep`, `follow_up`, `relationship_drift`, `owed_reply`, `decision_review`), and creates a kanban task per catch, then marks the catch `dispatched` (local write).

- **External reach:** only `hermes_client.kanban_create` → local board. No direct external write.
- **`suggested_prompt` → executed?** **Yes, transitively.** `_body_for` (L34–52) embeds `catch["suggested_prompt"]` verbatim into the task body under "Suggested action:". The body becomes the worker's instructions when the task is claimed. `suggested_prompt` is generated from templates in `engine/triggers.py` / `engine/bundle.py` that interpolate **`entity` names, meeting titles, and contact names** — all derived from ingested external data (calendar invites, iMessage/email senders). **This is a prompt-injection channel:** a calendar invite or message crafted with instruction-like text in its title/sender lands in the task body and is handed to an agent. It is not executed by Ambient, but it *is* executed downstream by the Hermes worker once dispatch + a dispatcher daemon are both live.
- **`assignee=` profile:** hard-coded `"default"` (L104). `hermes profile list` shows `default` = `qwen/qwen3.7-plus`, gateway running. The worker runs as this profile with whatever toolset it is configured for.
- **`--initial-status blocked`?** **No.** `kanban_create` (client.py L47–58) never passes `--initial-status`. `hermes kanban create` supports `{blocked,running}`; omitting it means the task defaults to the normal **ready/claimable** lifecycle state — **not blocked**. So dispatched tasks are immediately claimable by any running dispatcher. **This is the single most important gap for controlled autonomy.**
- **Race / ambiguous-catch → broad write:**
  - **No confidence/relevance gate.** `dispatch_pending` dispatches *every* `new` catch whose trigger is dispatchable, regardless of `relevance` score. A low-confidence, ambiguous catch is dispatched identically to a high-confidence one.
  - **Autonomy ladder bypassed.** The `autonomy_enabled` / `autonomy_ceiling` (internal-only) checks are **not consulted** here — this path is independent of, and broader than, the reversible-internal-only ladder it sits next to in `__main__.py`.
  - **Idempotency:** `idempotency_key=f"ambient-{catch_id}"` (L107) dedups re-dispatch of the same catch — good, prevents duplicate-task write amplification.
  - `relationship_radar` is **ON** in the live config, so `relationship_drift`/`owed_reply` catches (both dispatchable) are being produced right now. Only the OFF `hermes_dispatch` flag stops them from becoming tasks.

### 3. `brain/ambient/surface/api.py` — **LOW (loopback-only, but unauthenticated; predates 24h work)**

FastAPI app, docs disabled. **Bound to `127.0.0.1:8765`** (`SURFACE_HOST` in config.py L39; served in `__main__.py` L66/L588). `lsof` confirms it listens on `127.0.0.1` only (not `0.0.0.0`).

- **Truly loopback-only?** Yes — verified by both the bind constant and the live socket.
- **Mutating endpoints:** `POST /wipe` (**destructive — deletes local Ambient data**), `POST /act`, `POST /grade`, `POST /corner/*` (writes only local reach-state), `POST /coach`/`/brief` (read). **None reach any external system or Hermes.**
- **Network-accessible attacker?** Not directly — loopback bind blocks off-device access. **Caveats:** (a) **no authentication or Origin/Host check on any endpoint**, so any local process — or a browser via DNS-rebinding to `127.0.0.1:8765` — could POST `/wipe` or `/act`. Local blast radius only, but `/wipe` is destructive. (b) Out of scope but adjacent: a separate `ambient mcp --http --port 8766 --issuer https://…<tailnet>.ts.net` process **is exposed over Tailscale** (not loopback). That MCP surface, not this one, is the off-device attack surface worth a dedicated review.

### 4. `brain/ambient/__main__.py` — **MEDIUM (integration + one dead-path bug)**

- **Loop integration (L193–207):** inside the ~10-min predict block, `if not paused and settings.hermes_dispatch:` and a `next_hermes` throttle → `dispatcher.dispatch_pending(conn, limit=10)`. `settings = Settings.load()` is re-read each cycle (L186), so config changes take effect within one cycle **without a restart** — good for a hot kill switch. Errors are caught and logged, not fatal.
- **CLI `hermes-dispatch` (L346):** `--dry-run` calls `dispatcher.dry_run` (works). The non-dry-run branch (L357) calls **`dispatcher.run(conn)`, which does not exist** — `dispatcher.py` only defines `dispatch_pending` and `dry_run`. So `ambient hermes-dispatch` (live) raises `AttributeError` and creates **nothing**. Accidental safety net today; **also a latent bug** — whoever "fixes" it re-arms a manual live-dispatch path with no gate.
- **External reach:** none of its own; delegates to the dispatcher.

### 5. `brain/ambient/config.py` — **LOW**

- `hermes_dispatch: bool = False` (L170) and `hermes_dispatch_interval: int = 60` (L171). `load()` reads them with `False`/`60` defaults (L208–209). Interval floored at 10s when set via CLI (`max(10, …)`, `__main__.py` L339).
- Robust: on a corrupt/unreadable config it uses in-memory defaults **without** overwriting the file (L182–190), so it won't silently wipe a `paused`/off state.

---

## Default State

**DISABLED (propose-only).**
- Dataclass default `hermes_dispatch = False`; `load()` default `False`.
- **Live `config.json`** (`~/Library/Application Support/Ambient/config.json`) has **no `hermes_dispatch` key → resolves to `False`.** Dispatch is currently OFF.
- The Ambient brain **is running** (pid 46688) — but with dispatch off it produces catches without creating any kanban tasks.

---

## Exact Kill Switches Available Today

1. **`ambient config --hermes-off`** — sets `hermes_dispatch=False` and persists atomically to `config.json` (`__main__.py` L336–337). Primary, intended switch.
2. **`ambient config --hermes-on` guarded by `paused`** — the loop check is `if not paused and settings.hermes_dispatch`. Setting `"paused": true` in config halts dispatch **and** all other engines.
3. **Hot reload** — `Settings.load()` runs each ~10-min predict cycle, so editing `config.json` (flip `hermes_dispatch`→false or `paused`→true) takes effect within one cycle **without restarting the brain**.
4. **No Hermes executor** — no `hermes kanban dispatch`/`daemon` process is currently running, so even a created task will not execute. Not starting one is an external kill switch.
5. **Remove/rename the `hermes` binary** — `_run` then returns `{ok: false}`, `kanban_create` returns `ok:false`, no task is created and the catch is *not* marked dispatched (it retries next cycle harmlessly).
6. **Kill the brain** — `kill 46688` (or stop the `uv … ambient brain` supervisor 46687) stops the loop entirely.

---

## Specific Risks / Gaps Found

1. **Tasks are created READY, not BLOCKED.** No `--initial-status blocked`. The intended controlled-autonomy posture (create → human promotes) is absent; tasks are immediately claimable. **Highest-priority gap.**
2. **Autonomy ceiling is bypassed on this path.** `dispatch_pending` ignores `autonomy_enabled`/`autonomy_ceiling`. The "internal-only, reversible" ladder does not constrain what a dispatched Hermes worker can do.
3. **No confidence/relevance threshold.** Every `new` dispatchable catch is dispatched, ambiguous or not. Low-quality catches get the same treatment as high-confidence ones.
4. **Prompt-injection into the task body.** `suggested_prompt` (derived from external content: contact names, meeting/email titles) flows verbatim into the worker's instructions. A crafted invite/message title becomes agent instructions.
5. **`default` profile has unknown/unbounded toolset.** The worker executing dispatched tasks is a general qwen agent, not a sandboxed internal-only actor. Its capabilities (send, email, CRM) are governed by Hermes config, outside Ambient's control.
6. **Dead but loaded external-write code.** `client.send_message` (Telegram/etc.) and `webhook_subscribe` are one edit away from an external send; they carry no gate.
7. **Broken CLI live path (`dispatcher.run`).** Latent bug; re-arming it would add an ungated manual dispatch.
8. **Surface API has no auth.** `POST /wipe` and `/act` are unauthenticated on loopback; vulnerable to local-process abuse and DNS-rebinding. (Pre-existing, not 24h work.)
9. **Adjacent: Tailscale-exposed MCP (`:8766`).** Off-device surface outside this audit's scope — flag for separate review.

---

## Recommendations for the Controlled-Autonomy Design

1. **Create tasks BLOCKED, gate promotion on human action.** Pass `--initial-status blocked` in `kanban_create` for every Ambient-originated task; promote to ready only via an explicit human "approve" (e.g. the menubar `/act` → a dedicated `hermes kanban promote`). This alone converts the seam from "auto-execute" to "propose-and-approve."
2. **Route dispatch through the autonomy ladder.** Make `dispatch_pending` respect `autonomy_ceiling` and treat kanban dispatch as an *external* rung (higher than internal), gated separately and defaulting to never.
3. **Pin a constrained, dedicated profile.** Do not use `default`. Create an `ambient-readonly` (or draft-only) Hermes profile with a toolset that **cannot** send/email/mutate CRM, and assign to it. Externally-facing actions should produce drafts a human sends.
4. **Add a relevance/confidence threshold** before dispatch, and log (don't silently drop) anything skipped.
5. **Sanitize / fence `suggested_prompt`.** Treat it as untrusted data in the body (clearly delimited, labeled "proposed by Ambient, verify before acting"), never as authoritative instructions. Strip/escape instruction-like content.
6. **Remove or feature-flag `send_message` and `webhook_subscribe`** until an external-messaging design is reviewed. If kept, gate behind an explicit `hermes_external_send` flag (default off) with its own kill switch.
7. **Fix or delete the `dispatcher.run` CLI path** deliberately — and if fixed, make it honor the same block-by-default + autonomy gate as the loop.
8. **Add auth (or at minimum an Origin/Host allowlist) to the surface API**, and reconsider exposing `/wipe` at all.
9. **Add an integration guard test:** assert that any Ambient-originated kanban task is created blocked and assigned to the constrained profile — so a regression can't silently ship an auto-executing, `default`-profile task.

---

**Report path:** `~/ambient/docs/SAFETY-AUDIT-AMBIENT.md`
