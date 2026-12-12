# Safety Audit — Hermes Kanban Dispatch of Ambient-Originated Tasks

**Date:** 2026-07-08
**Scope:** What happens when an Ambient catch creates a Hermes kanban task, and the exact design for executing those tasks safely.
**Method:** Read-only audit of `~/.hermes/hermes-agent/` (kanban_db.py, kanban_tools.py, profiles.py, tools_config.py, toolsets.py, config.py) and `~/ambient/brain/ambient/hermes/`. No edits made outside this report.

---

## 1. Executive summary

Today an Ambient catch is dispatched to Hermes as a kanban task assigned to the profile literally named **`default`** — i.e. the root `~/.hermes` profile (currently model `qwen/qwen3.7-plus`, gateway running). The worker is spawned as `hermes -p default chat -q "work kanban task <id>"` with the **full `hermes-cli` toolset**: terminal/shell, file read+write, browser automation, code execution, web. `--workspace scratch` gives the worker a fresh working directory but **is not a sandbox** — the terminal tool can `cd` anywhere and read/write the whole filesystem, including `~/ambient`. Tasks are created with `initial_status=running`, so they auto-dispatch on the next 60-second dispatcher tick **with no human gate**.

**This is the core risk:** Ambient (a proposer that turns inbox/CRM signals into catches) can, unattended, cause a full-tool agent to run on your machine as your most-privileged profile.

**The fix is fully supported by Hermes today and requires no code changes to Hermes:**

1. Create a dedicated **`ambient-worker`** profile with a **restricted `platform_toolsets.cli`** (drop `terminal`, `code_execution`, `browser`, `computer_use`).
2. Point Ambient's dispatcher at `--assignee ambient-worker` instead of `default`.
3. Create Ambient tasks with `--initial-status blocked` so they sit in a queue until you explicitly `hermes kanban unblock <id>` (your "claim").
4. Keep `--max-runtime` on every task as an automatic kill, and know the manual kill switches (`hermes kanban block`, `hermes gateway stop`, kill the worker PID).

The change on the Ambient side is a one-line edit to `assignee` (+ optional `initial_status`) in `brain/ambient/hermes/dispatcher.py` / `client.py`.

---

## 2. Current dispatch → worker execution flow (with code references)

### 2a. Ambient side — catch → `hermes kanban create`

- `brain/ambient/hermes/dispatcher.py:dispatch_pending()` selects `new` catches whose trigger ∈ `DISPATCHABLE_TRIGGERS` (`meeting_prep`, `follow_up`, `relationship_drift`, `owed_reply`, `decision_review`), builds a title/body, and calls:
  ```
  hermes_client.kanban_create(
      title=..., body=..., assignee="default",
      workspace="scratch", idempotency_key=f"ambient-{catch_id}", max_retries=2)
  ```
  (`dispatcher.py:102-109`)
- `brain/ambient/hermes/client.py:kanban_create()` (`client.py:35-68`) shells out, `cwd=~/ambient/brain`:
  ```
  hermes kanban create <title> --body <body> --assignee default \
      --workspace scratch --idempotency-key ambient-<id> --max-retries 2 --json
  ```
- On success it marks the catch `dispatched` (`dispatcher.py:111-112`). **No `--initial-status`, no `--max-runtime`, no toolset scoping.**

### 2b. Hermes side — task row creation

- `hermes kanban create` → `kanban_db.create_task()` (`kanban_db.py:2386`). Relevant defaults: `workspace_kind="scratch"` (`:2393`), `initial_status="running"` (`:2406`, CLI default is also `running`). The task lands assignee=`default`, workspace_kind=`scratch`, and enters the ready/dispatch path (no parents → promotable).

### 2c. The dispatcher tick

- The gateway runs the dispatcher **embedded** (`config.py:2692` `dispatch_in_gateway: True`) every **60s** (`config.py:2695` `dispatch_interval_seconds: 60`).
- `dispatch_once()` (`kanban_db.py:6932`) takes a board-scoped single-writer lock, then `_dispatch_once_locked()` (`kanban_db.py:6998`):
  1. `release_stale_claims` / `detect_stale_running` / `detect_crashed_workers` (reclaim) — `:7045-7049`
  2. `enforce_max_runtime` (timeout kills) — `:7066`
  3. `recompute_ready` (promote todo→ready when parents done) — `:7067`
  4. Select `status='ready' AND claim_lock IS NULL` ordered by priority — `:7084`
  5. For each ready row: resolve assignee, `claim_task()`, resolve workspace, call `spawn_fn` — `:7140-7300`

### 2d. Assignee / profile resolution

- If the row has an assignee (Ambient always sets `default`), it is used directly. The **`kanban.default_assignee` config** (`config.py:2714`, currently `""`) is a *separate* fallback used **only for rows with no assignee** (`kanban_db.py:7144-7186`); it is not on Ambient's path.
- `profile_exists(assignee)` is checked (`:7201`). `"default"` is a special alias for `~/.hermes` and always exists (`profiles.py:375-380`), so it spawns.

### 2e. Workspace isolation (`scratch` / `dir:` / `worktree`)

- `resolve_workspace()` (`kanban_db.py:5505`):
  - `scratch` → fresh dir `<board-root>/workspaces/<task-id>/` (`:5532-5546`). Ephemeral; deleted on completion (`_is_managed_scratch_path` guard, `:4177+`).
  - `dir:<abs-path>` → that directory, must be absolute (traversal guard) (`:5547-5560`).
  - `worktree` → linked git worktree at `<repo>/.worktrees/<task-id>` (`:5561-5563`, `_resolve_worktree_workspace` `:5434`).
- **Isolation is CWD-only, not a sandbox.** `scratch` sets the worker's `cwd` and `TERMINAL_CWD` to the scratch dir (`_default_spawn`, `:7712-7726`), but the worker keeps the **user's real `HOME`** and unrestricted filesystem access through the terminal/file tools. Scratch does **not** isolate the worker from `~/ambient` or anything else on disk.

### 2f. The spawn — `_default_spawn` (`kanban_db.py:7662`)

Builds a fire-and-forget subprocess:
```
hermes -p <assignee> --accept-hooks [--skills ...] [-m <model>] \
       --toolsets <resolved cli toolsets> chat -q "work kanban task <id>"
```
Key env pinned into the child (`:7689-7769`): `HERMES_HOME=<profile dir>`, `HERMES_PROFILE=<assignee>`, `HERMES_KANBAN_TASK=<id>`, `HERMES_KANBAN_RUN_ID`, `HERMES_KANBAN_CLAIM_LOCK`, `HERMES_KANBAN_DB/BOARD/WORKSPACES_ROOT`, `TERMINAL_CWD=<workspace>`, and `TERMINAL_TIMEOUT`/`TERMINAL_MAX_FOREGROUND_TIMEOUT` derived from `max_runtime_seconds`.
- `start_new_session=True`, output → `<board-root>/logs/<id>.log`, returns the child PID (`:7811-7832`).
- **Toolset the worker gets:** `--toolsets` comes from `_resolve_worker_cli_toolsets()` (`kanban_db.py:7628`) = `_get_platform_tools(profile_cfg, "cli")`, i.e. the assignee profile's `platform_toolsets.cli`. For the `default` profile that is `hermes-cli` = `_HERMES_CORE_TOOLS` (`toolsets.py:430-434`) — **the full interactive surface: terminal, file, web, browser, code_execution, vision, memory, etc.** The task-scoped kanban lifecycle tools are auto-added because `HERMES_KANBAN_TASK` is set.

### 2g. What the worker does

- Because `HERMES_KANBAN_TASK` is set, `_check_kanban_mode()` (`kanban_tools.py:65`) exposes the kanban **lifecycle** tools (`kanban_show`, `kanban_complete`, `kanban_block`, `kanban_heartbeat`, `kanban_comment`, `kanban_create`), but **not** the orchestrator tools (`kanban_list`, `kanban_unblock`) — those are gated to profiles that carry the `kanban` toolset with no `HERMES_KANBAN_TASK` (`kanban_tools.py:82-93`). A worker is also ownership-scoped to its own task for destructive calls (`_enforce_worker_task_ownership`, `:135-164`).
- The worker performs the actual work with its full tool surface, then calls `kanban_complete` / `kanban_block`.

### 2h. Runtime limits & kill mechanisms (current)

- **`max_runtime_seconds`** (per task, `--max-runtime`): `enforce_max_runtime()` (`kanban_db.py:6085`) sends **SIGTERM, waits ~5s, then SIGKILL** (`:6130-6154`), marks the run `timed_out`, requeues `ready`. Ambient sets **no** max-runtime today → **no automatic time kill**.
- **`failure_limit`** (`config.py:2699` default **2**; per-task `--max-retries`): after N consecutive spawn/timeout/crash failures the task auto-blocks (`recompute_ready`/`_record_spawn_failure`, circuit breaker `kanban_db.py:3282+`, `6549+`). Ambient passes `max_retries=2`.
- **Claim TTL** `DEFAULT_CLAIM_TTL_SECONDS = 900` (`:171`) — stale claims reclaimed.
- **Crash detection** — `detect_crashed_workers` reclaims tasks whose worker PID vanished.

---

## 3. Profile isolation model

- Each profile is a fully independent `HERMES_HOME` under `~/.hermes/profiles/<name>/` with its **own `config.yaml`, `.env`, skills, memory, sessions, logs** (`profiles.py:1-20, 40-54`). The `default` profile *is* `~/.hermes` itself.
- **Tools/toolsets/config differ per profile.** The dispatcher resolves the assignee profile's `config.yaml` at spawn time and pins `--toolsets` from `platform_toolsets.cli` for that profile (`_resolve_worker_cli_toolsets`, `kanban_db.py:7628-7659`). So **a profile's `config.yaml` is exactly the lever that controls what a worker assigned to it can do.**
- Toolset model:
  - Composite `hermes-cli` = `_HERMES_CORE_TOOLS` (everything) — `toolsets.py:430`.
  - Individual configurable toolset keys (`tools_config.py:59-86`): `web, browser, terminal, file, code_execution, vision, video, image_gen, video_gen, x_search, tts, skills, todo, memory, context_engine, session_search, clarify, delegation, cronjob, homeassistant, spotify, discord, discord_admin, computer_use`.
  - `platform_toolsets.cli` accepts a **list of individual toolset names** instead of the `hermes-cli` composite; `_get_platform_tools()` (`tools_config.py:1637`) resolves each. That is how you narrow a worker's surface.
- **`.env` isolation caveat:** a new profile gets its own `.env` (mode 0600), but if it lacks a key the process still inherits shell-env credentials. Don't rely on the profile boundary for secrets; rely on it for **toolset scope**.
- Profile deletion is defensive: `delete_profile` stops the gateway + any profile-bound backends before `rmtree` (`profiles.py:1392-1461`), so deleting a runaway profile is a real containment step.

---

## 4. Explicit answers

**Q: Can I create an `ambient-worker` profile with a restricted toolset and assign Ambient kanban tasks to it?**
**Yes.** Create the profile, restrict `platform_toolsets.cli` in *its* `config.yaml`, and pass `--assignee ambient-worker` when Ambient creates tasks. The dispatcher pins that profile's toolset onto the worker (`_resolve_worker_cli_toolsets`), so the worker physically cannot call tools you omit.

**Q: Exact `hermes` CLI command to create a profile, its `config.yaml` layout, and how to restrict its toolset?**
```bash
# 1. Create an isolated profile, no bundled skills, no shell wrapper alias.
hermes profile create ambient-worker --no-skills --no-alias \
  --description "Restricted worker for Ambient-originated kanban tasks. No shell/code/browser."

# 2. Restrict its toolset. Edit ~/.hermes/profiles/ambient-worker/config.yaml
#    so platform_toolsets.cli lists ONLY safe individual toolsets:
```
```yaml
# ~/.hermes/profiles/ambient-worker/config.yaml  (relevant keys)
platform_toolsets:
  cli:
    - file          # read/write/patch/search (scoped to workspace via TERMINAL_CWD)
    - web           # web_search / web_extract
    - memory
    - todo
    - skills
    # deliberately OMITTED: terminal, code_execution, browser, computer_use,
    #                       discord_admin, cronjob, delegation
```
```bash
# 3. Verify what the worker will actually get:
hermes -p ambient-worker tools          # inspect the resolved CLI tool surface
```
Notes:
- Drop `terminal` and `code_execution` to remove arbitrary shell/code execution — the single biggest lever. Drop `browser`/`computer_use` to remove GUI/host control. Keep `file` only if you want the worker to write drafts (it is CWD-pinned to the scratch dir but not chrooted; for read-only drafting you can omit `file` too and have it return text via `kanban_complete`).
- The kanban lifecycle tools are injected automatically for workers regardless of this list, so completion/blocking still works.
- Give the profile the model you want it to use via the same `config.yaml` `model:` key (independent of the `default` profile).

**Q: How do I make a kanban task sit in a queue until I explicitly claim it? (`--initial-status blocked`)**
Create it blocked; blocked tasks are **never** selected by the dispatcher (it only picks `status='ready'`). They stay put until you unblock:
```bash
hermes kanban create "<title>" --body "<body>" --assignee ambient-worker \
  --workspace scratch --initial-status blocked --max-runtime 20m \
  --idempotency-key ambient-<catch_id> --json
# ... task sits in 'blocked' ...
hermes kanban list --status blocked        # review the queue
hermes kanban unblock <task_id>            # YOUR EXPLICIT CLAIM → goes 'ready' → dispatched next tick
```
A plain `--initial-status blocked` (no dependency `kind`) does **not** auto-resume — only `kind=dependency` blocks auto-resume when a parent finishes (`kanban_tools.py` block semantics; `_GOAL_MODE_BLOCK_ALLOWED_KINDS`). So this is a true manual gate.

**Q: What is the hard kill switch if a worker starts doing bad things?**
Layered, fastest first:
1. **Kill the running worker process:** find its PID (`hermes kanban show <id>` surfaces the run; PID is tracked in `tasks.worker_pid`) and `kill -TERM <pid>` (then `-KILL`). The dispatcher will see the PID gone and reclaim the task.
2. **Stop the whole dispatch engine:** `hermes gateway stop` — the dispatcher is embedded in the gateway (`dispatch_in_gateway: True`), so stopping the gateway halts all new spawns immediately. (Or set `kanban.dispatch_in_gateway: false` in config to durably disable in-gateway dispatch.)
3. **Block the task so it never respawns:** `hermes kanban block <id> --reason "safety hold"` (blocked tasks are not dispatched). Use `--max-retries 1` at create time so a misbehaving task trips the circuit breaker after one failure.
4. **Automatic time kill:** always set `--max-runtime` (e.g. `20m`). `enforce_max_runtime` SIGTERM→SIGKILLs the worker at the cap.
5. **Nuclear / containment:** `hermes profile delete ambient-worker` stops the profile's gateway + backends and removes it (`profiles.py:1392+`). Removes the ability to spawn under that identity entirely.

There is no single "emergency stop everything" verb; #1+#2 together is the effective hard stop.

**Q: What does `default_assignee` resolve to if the ambient-dispatcher passes `assignee=default` with no further config?**
Two different things — don't conflate them:
- Ambient passes the **literal assignee string `"default"`**, which the dispatcher resolves to the **built-in `default` profile = `~/.hermes`** (your root profile, full `hermes-cli` toolset, current model `qwen/qwen3.7-plus`). This is what runs today.
- The **`kanban.default_assignee` config value** (`config.py:2714`) is currently `""` and is only consulted for rows that have **no** assignee at all (`kanban_db.py:7144-7186`). Because Ambient always sets `assignee="default"`, that config path is never hit; if Ambient instead sent an *empty* assignee and `default_assignee` were `""`, the task would park in `skipped_unassigned` forever (never spawned).

---

## 5. The exact design we need for `ambient-worker`

**Goal:** Ambient can propose execution, but nothing runs until you claim it, and even when it runs it cannot execute shell/code/browser actions.

1. **Profile:** `ambient-worker`, `--no-skills --no-alias`, `config.yaml` `platform_toolsets.cli: [file, web, memory, todo, skills]` (no `terminal`, `code_execution`, `browser`, `computer_use`). Set its own `model:`.
2. **Task creation (Ambient dispatcher):** change `assignee="default"` → `assignee="ambient-worker"`, add `initial_status="blocked"`, add `max_runtime` (e.g. `"20m"`), keep `workspace="scratch"`, keep the `ambient-<catch_id>` idempotency key, keep `max_retries=1`.
3. **Human claim step:** review `hermes kanban list --status blocked`; `hermes kanban unblock <id>` to release into execution. (Optionally build this into an Ambient approval surface.)
4. **Kill switches wired in:** per-task `--max-runtime`; know `hermes kanban block`, `hermes gateway stop`, PID kill; `hermes profile delete ambient-worker` as containment.
5. **Ambient code change (single seam):** `brain/ambient/hermes/client.py:kanban_create` already accepts `assignee`/`workspace`; add an `initial_status` + `max_runtime` passthrough, and set `assignee="ambient-worker"`, `initial_status="blocked"` at the call site in `dispatcher.py:102-109`. No Hermes changes required.

Optional hardening:
- Set `kanban.max_in_progress_per_profile: 1` (`config.py:2723`) so `ambient-worker` can never run more than one worker at a time.
- Use `--workspace dir:~/ambient/.ambient-worker-scratch` if you want a stable, inspectable output dir instead of an ephemeral scratch that's deleted on completion.

---

## 6. Verification steps

```bash
# Profile exists and is isolated
hermes profile list                       # ambient-worker present, its own model
ls ~/.hermes/profiles/ambient-worker/      # own config.yaml, .env, skills/

# Toolset really is restricted (should NOT list terminal / code_execution / browser)
hermes -p ambient-worker tools

# A blocked task does NOT dispatch
hermes kanban create "safety probe" --body "return the text OK, do nothing else" \
  --assignee ambient-worker --workspace scratch --initial-status blocked \
  --max-runtime 5m --json
hermes kanban list --status blocked        # probe is here
# wait > 60s (a dispatcher tick) and confirm it did NOT move to running:
hermes kanban list --status running        # probe absent

# Claim it and confirm it runs under the restricted profile
hermes kanban unblock <task_id>
hermes kanban show <task_id>               # run.profile == ambient-worker
cat ~/.hermes/kanban/**/logs/<task_id>.log 2>/dev/null || \
  hermes kanban log <task_id>              # confirm no shell/code tool calls were possible

# Kill-switch drills
hermes kanban block <task_id> --reason "drill"     # stops respawn
hermes gateway status && hermes gateway stop        # halts all dispatch
# (restart when done: hermes gateway start)
```

**Expected results:** `hermes -p ambient-worker tools` omits terminal/code/browser; the blocked probe never appears in `running` until unblocked; after unblock the run's profile is `ambient-worker`; `max-runtime` and `block`/`gateway stop` demonstrably stop execution.

---

### Appendix — key source references
- Ambient: `brain/ambient/hermes/dispatcher.py:92-125`, `brain/ambient/hermes/client.py:35-68`
- Dispatch: `kanban_db.py` `dispatch_once:6932`, `_dispatch_once_locked:6998`, `_default_spawn:7662`, `resolve_workspace:5505`, `enforce_max_runtime:6085`, `_resolve_worker_cli_toolsets:7628`
- Config: `config.py:962` (`toolsets: [hermes-cli]`), `config.py:2699` (`failure_limit: 2`), `config.py:2714` (`default_assignee: ""`), `config.py:2723` (`max_in_progress_per_profile`)
- Toolsets: `tools_config.py:59-86` (individual keys), `tools_config.py:1637` (`_get_platform_tools`), `toolsets.py:430` (`hermes-cli` = full core)
- Profiles: `profiles.py:990` (`create_profile`), `profiles.py:1463` (`delete_profile`)
- Kanban tools gating: `kanban_tools.py:65` (`_check_kanban_mode`), `:82` (orchestrator), `:135` (ownership), `KANBAN_CREATE_SCHEMA:1390`
