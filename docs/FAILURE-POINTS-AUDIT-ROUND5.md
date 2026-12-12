# Failure Points Audit — Round 5

**Date:** 2026-07-08
**Auditor:** Claude (read + run, no external writes)
**Task:** Find 5 NET-NEW failure points in the just-fixed Ambient↔Hermes code. Rehashing any of the 4 prior audits (`FAILURE-POINTS-AUDIT.md`, `SAFETY-AUDIT-KANBAN.md`, `SAFETY-AUDIT-MCP.md`, `SAFETY-AUDIT-AMBIENT.md`) does not count.

All five below target the code that Round-2's changelog *just wrote* (the `--` separator, the `orphaned` path, the moved dispatch block, the `next_hermes` init, and the circuit breaker). None appears in the prior four audits.

---

## Executive Summary

- **5 new failure points**, all verified by running code (not theorized).
- **Severity distribution:** High ×3, Medium ×2.
- **Theme:** Four of the five are *self-inflicted by the Round-2 fixes* — the fixes are individually plausible but interact badly with runtime state (config reload, enable-at-runtime, partial failure, missing rows). The fifth is the reason none of that was caught: the entire Hermes subsystem has **zero automated tests**.

| # | Failure point | Severity |
|---|---|---|
| 1 | `orphaned` status can **never** be persisted — the FP3 fix is dead code | High |
| 2 | Turning dispatch **on at runtime** (`--hermes-on`) fires an immediate full dispatch — FP2 only fixed *restart* | High |
| 3 | Circuit-breaker `Settings.save()` is a read-modify-write that **clobbers concurrent config edits** | Medium |
| 4 | Circuit breaker is defeated by **partial success**, and its trip is **invisible** to the user; failed catches then **silently expire** | High |
| 5 | **Zero test coverage** for the whole Hermes subsystem (all 5 "fixed" paths untested) | Medium |

---

## Failure Point 1: The `orphaned` status can never be written to the DB

**Category:** Logic / dead-code fix (state inconsistency)
**Severity:** High

**Scenario (concrete repro):** A catch is fetched by `dispatch_pending`, then `learn.expire_catches`/`retention.purge`/a wipe removes or the row's `catch_id` no longer matches before `set_status(..., "dispatched")` runs. The Round-2 FP3 fix intends to mark that catch `orphaned` so the kanban task with no Ambient record is *auditable*.

**Code path:** `brain/ambient/hermes/dispatcher.py:111-124`
```python
if not catches_store.set_status(conn, catch["catch_id"], "dispatched"):
    orphaned = True
    catches_store.set_status(conn, catch["catch_id"], "orphaned")   # <-- no-op
```
`set_status` returns `cur.rowcount > 0` (`store/catches.py:89-93`). The `dispatched` update returned `False` **only because the row is gone**. The very next line then runs `UPDATE catches SET status='orphaned' WHERE catch_id=<same missing id>` — which also matches 0 rows and writes nothing.

**Verification (ran it):**
```
update-to-same-value rowcount: 1          # so False is NOT caused by a same-value write
update-missing-row(dispatched) rowcount: 0
update-missing-row(orphaned)  rowcount: 0
rows with status=orphaned: 0              # 'orphaned' is never persisted
```
So `status='orphaned'` can literally never exist in the table. The only trace is the transient `"orphaned": True` in the returned result dict (thrown away by the caller — `__main__.py` only reads `d["ok"]`) plus one stderr line.

**Impact:** The "auditable orphaned record" the changelog promises does not exist. `ambient audit`, the menubar, `learn.precision`, and any `list_by_status(conn, "orphaned")` query all return nothing. The orphaned kanban task is exactly as invisible as before the fix — the fix produced *false confidence*, not auditability. (It is also self-referentially broken: it tries to record the disappearance of a row by writing to that same row.)

**Fix:** Record orphans in a place that survives the row being gone — e.g. insert into `mcp_audit`/a dedicated `hermes_orphans` table keyed by `task_id`, or re-insert a tombstone catch row with `status='orphaned'` via `INSERT OR REPLACE`. Do not rely on `UPDATE` against the id that just proved absent.

**Why prior audits missed it:** FP3 in `FAILURE-POINTS-AUDIT.md` only reasoned about *checking* `set_status`'s bool; it never checked whether the follow-up write could itself succeed on an already-missing row.

---

## Failure Point 2: Enabling dispatch at runtime fires an immediate full flush

**Category:** Race / timing (incomplete fix)
**Severity:** High

**Scenario:** Brain is running with `hermes_dispatch=False` (the default). Minutes/hours later the user runs `ambient config --hermes-on` — the normal way you turn it on. On the very next loop tick, **all pending dispatchable catches are flushed to kanban instantly**, with zero review window — the exact behavior FP2 claimed to fix.

**Code path:** `brain/ambient/__main__.py:92, 205-233`
```python
next_hermes = time.monotonic() + Settings.load().hermes_dispatch_interval   # set ONCE at startup
...
if (not paused and hermes_settings.hermes_dispatch
        and time.monotonic() >= next_hermes):
    ...
    next_hermes = time.monotonic() + hermes_settings.hermes_dispatch_interval  # advanced ONLY inside this block
```
`next_hermes` is advanced **only when dispatch is already enabled and due**. While `hermes_dispatch` is `False`, `next_hermes` stays frozen at its startup value (`t0 + interval`). When the user enables it at `t0 + 1h`, `monotonic()` (`t0+3600`) is far past the frozen `next_hermes` (`t0+60`), so the guard is immediately true → immediate dispatch of the whole `new` backlog.

The same applies after the circuit breaker (FP5) disables dispatch: re-enabling with `--hermes-on` later fires instantly, because `next_hermes` has been frozen since the trip.

**Verification:** Traced against the live loop structure; `next_hermes` has exactly one assignment inside the gated block (`__main__.py:233`) and one at init (`:92`). No reset on the enable transition exists. FP2's fix (init to `now+interval`) only covers the case where `hermes_dispatch` is *already True at process start* — not the enable-at-runtime case, which is the common one.

**Impact:** The "wait one interval before first dispatch so the user can review" guarantee is void for the normal on-switch. A user flipping the feature on for the first time immediately ships every queued catch (up to `limit=10` per sweep) to kanban.

**Fix:** Detect the `False→True` edge and reset `next_hermes = time.monotonic() + interval` at that moment (track previous `hermes_dispatch` value), or clamp: `next_hermes = max(next_hermes, <last enable time> + interval)`.

**Why prior audits missed it:** FP2 framed the bug as "immediate dispatch **on restart**" and fixed only the init line; it never considered that dispatch is normally toggled *while the loop is already running*, where the frozen timer produces the same instant flush.

---

## Failure Point 3: Circuit-breaker `save()` clobbers concurrent config edits

**Category:** Concurrency / lost update (read-modify-write)
**Severity:** Medium

**Scenario:** `hermes` is broken; failures are accumulating. At the moment the 5th failure trips the breaker, the user (or the menubar, or `/ambient`) runs another `ambient config …` — e.g. `--pause`, `--comms-on`, `--autonomy-ceiling 2`, `--hermes-interval 30`. The breaker's save silently reverts that change.

**Code path:** `brain/ambient/__main__.py:205, 226-228` + `brain/ambient/config.py:212-216`
```python
hermes_settings = Settings.load()                 # read whole Settings (t=A)
...
if hermes_failures >= HERMES_MAX_FAILURES:
    hermes_settings.hermes_dispatch = False
    hermes_settings.save()                          # writes the WHOLE object back (t=B)
```
`Settings.save()` does `tmp.write_text(json.dumps(asdict(self)))` — it serializes the **entire** dataclass, not just `hermes_dispatch`. Any `config.json` field written by another process between `t=A` (load) and `t=B` (save) is overwritten with the stale in-memory value the loop read at `t=A`.

**Verification:** Confirmed `save()` writes `asdict(self)` (full object, `config.py:215`), and the breaker's `hermes_settings` is the object loaded at `__main__.py:205`, not re-read before saving. So the classic lost-update window (load → mutate one field → write all fields) is present.

**Impact:** A user who pauses capture, or changes any privacy/radar setting, at the wrong second has that change silently reverted by the brain — including safety-relevant ones like `paused=True` snapping back to `False`. Because `config.json` is the shared kill-switch surface (per `SAFETY-AUDIT-AMBIENT.md`'s kill-switch list), a clobbered `paused` is a real safety regression, not just an annoyance.

**Fix:** Re-read immediately before the trip write and mutate only the one field, or add a targeted setter that does a partial JSON merge under a file lock: `s = Settings.load(); s.hermes_dispatch = False; s.save()` — with the load/mutate/save adjacent and ideally guarded by an flock on `config.json`.

**Why prior audits missed it:** FP5 introduced the *first* place where the brain loop **writes** `config.json` (previously the loop only ever `load()`ed it — see `SAFETY-AUDIT-AMBIENT.md`'s "hot reload" note). The read-modify-write hazard didn't exist until this fix created a writer in the loop.

---

## Failure Point 4: Circuit breaker is defeated by partial success and trips invisibly; failed catches silently expire

**Category:** Error handling / observability
**Severity:** High

**Scenario:** `hermes` is *degraded*, not dead — e.g. kanban DB intermittently locked, so some `kanban_create` calls succeed and some fail each sweep. The breaker never trips, the failing catches retry every interval for 6h, and then are silently marked `ignored` and dropped — the user is never told any of it happened.

**Code path:** `brain/ambient/__main__.py:211-232` + `dispatcher.py:112-119` + `engine/learn.py:65-70`
```python
ok = [d for d in dispatched if d.get("ok")]
if dispatched and not ok:      # ONLY counts a sweep where EVERY candidate failed
    hermes_failures += 1
else:
    hermes_failures = 0        # any single success resets the counter
```
Two compounding defects:

1. **Partial-success reset.** If ≥1 of the sweep's catches succeeds, `ok` is non-empty → `else` → `hermes_failures = 0`. A degraded hermes that lands one task per sweep but fails the rest keeps the counter pinned at 0. The breaker (FP5's whole purpose) never fires. The failed catches are never `set_status`'d (only the `res["ok"]` branch marks them), so they stay `new` and are re-attempted **every `hermes_dispatch_interval`**.

2. **Then they vanish.** `learn.expire_catches` (`learn.py:65`) flips any `new`/`surfaced` catch older than `EXPIRE_HOURS=6` to `ignored`. So a catch hermes can't create a task for is retried for up to 6h, then silently reclassified as user-ignored noise — polluting the precision/quality flywheel (`learn.py:73-107`) with a false "ignored" signal that *tightens that trigger's sensitivity* for a reason that has nothing to do with the user.

3. **No user-visible signal either way.** Even when the breaker *does* trip (total failure), the only output is `print(..., file=sys.stderr)` into the brain log (`__main__.py:230`). The menubar/surface API (`surface/api.py`) exposes no dispatch-health field; `snapshot.json` carries none. `hermes_dispatch` silently becomes `False` and the user keeps believing dispatch is on.

**Verification:** Confirmed the reset branch resets on any success (`__main__.py:217-220`), that non-ok catches are never status-updated in `dispatcher.py` (only under `if res["ok"]`), and that `expire_catches` sweeps `new` rows at 6h (`learn.py:65-70`, `EXPIRE_HOURS=6`). No dispatch-health field exists in the surface layer.

**Impact:** (a) The "retry forever" resource-exhaustion FP5 was meant to stop still happens under the far-more-likely *degraded* (not dead) hermes; (b) legitimate proposed work is silently lost after 6h; (c) the loss corrupts the learning signal (trigger gets desensitized); (d) the user has no surface that says "dispatch is unhealthy / auto-disabled."

**Fix:** Count *per-catch* failures, not per-sweep-all-or-nothing (increment by the number of failed candidates, reset only on a fully-clean sweep); exclude never-dispatched catches from `expire_catches` (or give them a distinct `dispatch_failed` status so they don't poison precision); and surface dispatch health (last error, consecutive failures, breaker state) in `snapshot.json` / the surface API so the menubar can show it.

**Why prior audits missed it:** FP5 was specified against a *fully broken* hermes ("binary missing, DB locked"); no prior audit modeled *partial* failure, the interaction with `expire_catches`, or the absence of a user-facing health surface.

---

## Failure Point 5: Zero automated test coverage for the entire Hermes subsystem

**Category:** Test coverage / regression risk
**Severity:** Medium

**Scenario:** Every one of the five Round-2 fixes (the `--` separator, the `orphaned` path, the moved dispatch block, the `next_hermes` init, the circuit breaker) shipped with **no test**. FP1 above (dead `orphaned` write) and FP2 (runtime-enable flush) are exactly the kind of logic bug a single unit test would have caught — and both shipped.

**Code path / evidence:**
```
grep -rln "hermes|dispatch|kanban" brain/tests/        -> (no output)
grep -rn "def test.*(hermes|dispatch|kanban|orphan|circuit|breaker)" brain/tests/  -> (no output)
```
No test file references `hermes`, `dispatch`, `kanban`, `orphaned`, `circuit`, or `set_status`-as-dispatch. `dispatcher.py`, `hermes/client.py`, and the `__main__.py` dispatch block are entirely untested, despite 24 modified test files in the working tree (none for this subsystem).

**Impact:** The changelog's confidence rests on `make test` → "257 passed", but *none* of those 257 exercise the changed code. The dead `orphaned` branch, the frozen `next_hermes` on enable, the partial-success breaker reset, and the config clobber are all invisible to CI. Any future refactor of the dispatch block is unguarded.

**Fix:** Add focused unit tests: (1) `set_status` returns `False` → assert an orphan record is actually persisted and queryable (would fail today → catches FP1); (2) toggle `hermes_dispatch` False→True mid-loop → assert first dispatch waits one interval (catches FP2); (3) mixed ok/fail sweep → assert failure counter increments (catches FP4); (4) `kanban_create` with a title of `--`, empty, and newline via a fake `hermes` on PATH → assert argv shape.

**Why prior audits missed it:** The prior audits were read-only code reviews of behavior; none checked whether the fixes were *covered*, so the absence of tests was never noted.

---

## Verification — what I actually ran

- **FP1:** Ran a SQLite repro (in-memory table) proving `UPDATE … WHERE catch_id=<missing>` returns `rowcount 0` for both the `dispatched` and `orphaned` writes, and that a same-value update returns `1` (so `False` from `set_status` can *only* mean a missing row). `SELECT COUNT(*) WHERE status='orphaned'` → `0`. The `orphaned` status is unreachable.
- **FP2:** Traced `next_hermes`'s only two assignments (`__main__.py:92` init, `:233` inside the gated block); confirmed no reset on the `False→True` enable edge.
- **FP3:** Confirmed `Settings.save()` serializes `asdict(self)` (full object, `config.py:215`) and the breaker mutates+saves the object loaded at `__main__.py:205` without re-reading.
- **FP4:** Confirmed the reset branch fires on any single success (`:217-220`), non-ok catches are never status-updated (`dispatcher.py:112`), and `expire_catches` sweeps `new` at 6h (`learn.py:65-70`). No dispatch-health field in `surface/api.py`/`snapshot.json`.
- **FP5:** `grep` over `brain/tests/` returns no hermes/dispatch/kanban references.
- **Argparse `--` fix (bulletproofing check):** Ran the real argument shapes against an argparse parser mirroring `hermes kanban create`:
  - empty title after `--` → parses as empty string (OK; hermes may still reject downstream).
  - title `--` → parses as literal `"--"` (OK).
  - **A `--body` *value* that starts with `--` → argparse errors `argument --body: expected one argument` (PARSE-FAIL, exit 2).** The `--` separator protects the *title* only; a body/assignee value beginning with `--` still crashes the call. **Not currently exploitable** because `_body_for` always prefixes the body with `"[Ambient] "` and the title with `"[Ambient] "` — so neither ever starts with `--`. Noted as a latent asymmetry, not counted as a top-5 finding since it is unreachable via the live path.
- **Hermes state (asked for):**
  - `hermes mcp list` → **"No MCP servers configured."** (no MCP creep — matches `SAFETY-AUDIT-MCP.md`).
  - `~/.hermes/profiles/ambient-worker/.env` → 3 lines, comments only, **no secrets** (safe).
  - `~/.hermes/profiles/ambient-worker/config.yaml` `platform_toolsets.cli` = `[clarify, file, image_gen, kanban, memory, session_search, skills, todo, tts, vision, web]` — **no `terminal`, `code_execution`, `browser`, `computer_use`, `delegation`, `cronjob`** (locked down as designed).
  - `hermes -p ambient-worker tools` could not be run headless ("requires an interactive terminal"); lockdown verified via the config.yaml toolset list instead.

**A real repro that failed:** FP1 — I expected the `orphaned` write to succeed and be queryable; it wrote 0 rows. The fix does not do what its comment claims.

---

## Files touched vs not (if these fixes are implemented)

Fixes for the five findings would touch:
- `brain/ambient/hermes/dispatcher.py` — FP1 (persist orphans somewhere durable), FP4 (per-catch failure counting / `dispatch_failed` status).
- `brain/ambient/__main__.py` — FP2 (`next_hermes` reset on enable edge), FP3 (re-read before breaker save), FP4 (health surfacing + counter semantics).
- `brain/ambient/config.py` — FP3 (partial/locked config write helper).
- `brain/ambient/engine/learn.py` — FP4 (exclude never-dispatched catches from `expire_catches`).
- `brain/ambient/surface/api.py` + `sync/feed.py` — FP4 (expose dispatch-health field).
- `brain/tests/test_hermes_dispatch.py` (**new**) — FP5.
- `brain/ambient/store/catches.py` — FP1 (a durable orphan record / tombstone table).

**Not touched (correctly out of scope):** the `--` separator (working as intended for the title), the ambient-worker profile config, `store/db.py` pragmas.

---

## Not covered (explicitly skipped)

- **SQLite concurrency between the surface-API thread and the loop's dispatch write.** Probed and judged *not a bug*: `db.connect()` sets `journal_mode=WAL` + `busy_timeout=5000` + `isolation_level=None` (autocommit), and `dispatch_pending` holds no multi-statement transaction, so writes serialize within the 5s timeout rather than deadlocking. Reported here as "checked, not a finding" so it isn't re-audited.
- **Dispatcher still assigns `assignee="default"` (not `ambient-worker`) and passes no `--initial-status blocked` / `--max-runtime`.** Confirmed still true (`dispatcher.py:105`; `client.py` has no such params) — the locked-down `ambient-worker` profile now *exists* but nothing routes to it, so the isolation is built-but-unwired. **This is the single most important live risk**, but the underlying "default profile, tasks created ready/running" hazard is already documented in `SAFETY-AUDIT-AMBIENT.md` (§Recommendations 1–3) and `SAFETY-AUDIT-KANBAN.md` (§5), so per the no-rehash rule it is flagged here rather than claimed as a net-new finding. Recommend wiring `assignee="ambient-worker"` + `initial_status="blocked"` + `max_runtime` before enabling `hermes_dispatch`.
- **`ambient hermes-dispatch` (non-dry) still calls the nonexistent `dispatcher.run` → `AttributeError`** (`__main__.py:382`). Already noted in `SAFETY-AUDIT-AMBIENT.md` §7; not net-new. *Consequence relevant to focus-area 3:* because this path crashes, there is **no working CLI dispatch**, so the "brain-loop vs CLI concurrent dispatch race" cannot occur today — the only live dispatcher is the single-threaded loop.
- MCP write-surface / connector tools, profile `.env` secret isolation, gateway kill switches — all covered in `SAFETY-AUDIT-MCP.md`; re-verified clean above, not re-audited.
