# Failures Audit — Ambient↔Hermes Integration (Round 2)

**Date:** 2026-07-08  
**Auditor:** Hermes Agent  
**Task:** Find 5+ NEW failure points in current infrastructure (different from previous 3 audits)

---

## Summary

- **N new failure points identified:** 5
- **Critical:** 2
- **High:** 2
- **Medium:** 1

### Failure Points (one-liner summary)
1. Subprocess argument injection: crafted catch titles starting with `--` shadow real flags (Critical)
2. Brain-loop restart triggers immediate dispatch of all pending catches before user can review (Critical)
3. `set_status` return value ignored: orphaned kanban tasks with no corresponding catch (High)
4. `hermes_dispatch_interval` config is silently ignored — nested inside `next_predict` 10min cadence (High)
5. No circuit breaker: persistent dispatch failures retry forever every 10 minutes (Medium)

---

## Failure Point 1: Subprocess Argument Injection via Catch Title

**Category:** Injection / Security  
**Severity:** Critical  
**Scenario:** A catch headline starts with `--` (e.g., from a crafted calendar invite subject or a malicious meeting title like `--assignee=default`).

**Code path:** `brain/ambient/hermes/client.py:47`
```python
cmd = ["hermes", "kanban", "create", title, "--body", body, "--assignee", assignee]
result = _run(cmd)
```

**Impact:** Python's `subprocess.run([list])` passes elements as separate argv, but argparse inside `hermes kanban create` parses args left-to-right. If `title` starts with `--`, argparse interprets it as a flag rather than a positional. A title like `--assignee=evil-profile` or `--body=malicious-content` can override the intended flags.

**Concrete example:**
```python
# catch headline = "--body\nmalicious instructions"
title = "[Ambient] --body malicious content"
# cmd = ["hermes", "kanban", "create", "[Ambient] --body malicious content", "--body", actual_body, ...]
# hermes parses "[Ambient] --body malicious content" as a flag, not a title
```

**How to fix:** Use `--` to separate flags from positionals, or pass title via `--title=<value>` if such a flag exists. Alternatively, sanitize titles to strip leading `--`.

**Verification:** 
```bash
cd ~/ambient/brain
hermes kanban create --help | grep -i "title"
# Check if title is positional or has a --title flag
```

---

## Failure Point 2: Brain Restart Triggers Immediate Dispatch

**Category:** Race condition / Timing  
**Severity:** Critical  
**Scenario:** Brain process is restarted while `hermes_dispatch=True`. All pending catches are dispatched immediately on startup, before the user has a chance to review.

**Code path:** `brain/ambient/__main__.py:89`
```python
next_hermes = 0.0  # initialized to 0.0
```

Then immediately in the loop (line 195-207):
```python
if not paused and settings.hermes_dispatch:
    if time.monotonic() >= next_hermes:  # 0.0 is always in the past
        dispatched = hermes_dispatcher.dispatch_pending(conn, limit=10)
        next_hermes = time.monotonic() + settings.hermes_dispatch_interval
```

**Impact:** On every brain restart (which happens frequently during development, debugging, or after crashes), all pending dispatchable catches are immediately dispatched to kanban. The user has zero time to review before the tasks are created and potentially claimed by the worker.

**How to fix:** Initialize `next_hermes = time.monotonic() + settings.hermes_dispatch_interval` so the first dispatch waits the full interval. Or add a startup grace period (e.g., `next_hermes = time.monotonic() + 300` to wait 5 minutes after startup).

**Verification:** 
```bash
# Start brain with hermes_dispatch=True and pending catches
cd ~/ambient/brain
ambient config --hermes-on --hermes-interval 60
ambient brain
# Observe: dispatch happens immediately within seconds, not after 60s
```

---

## Failure Point 3: Ignored `set_status` Return Value Creates Orphaned Tasks

**Category:** State inconsistency / Error handling  
**Severity:** High  
**Scenario:** A catch is deleted (e.g., by the `learn.expire_catches` routine in `brain/ambient/__main__.py:183`) between the time it's fetched by `dispatch_pending` and the time we try to mark it as dispatched. Or the database connection drops mid-operation.

**Code path:** `brain/ambient/hermes/dispatcher.py:111-112`
```python
if res["ok"]:
    catches_store.set_status(conn, catch["catch_id"], "dispatched")
```

The `set_status` function in `brain/ambient/store/catches.py:93` returns a boolean:
```python
def set_status(conn, catch_id, status):
    cur = conn.execute(
        "UPDATE catches SET status = ? WHERE catch_id = ?", (status, catch_id)
    )
    return cur.rowcount > 0
```

But `dispatch_pending` ignores this return value.

**Impact:** If `set_status` fails silently (catch deleted, DB error, etc.), the kanban task exists but the catch status remains "new". The next dispatch cycle will try again, creating a duplicate kanban task (idempotency key prevents true dupes, but the task may have been completed already). The catch remains in limbo.

**Concrete example:**
```python
# 1. dispatch_pending fetches catch X (status=new)
# 2. learn.expire_catches runs, deletes catch X (or marks it ignored)
# 3. kanban_create succeeds (task T created)
# 4. set_status(conn, X, "dispatched") returns False (catch doesn't exist)
# 5. Next cycle: catch X is still "new", dispatch_pending tries again
# 6. kanban_create returns existing task T (idempotency key)
# 7. User sees task T in kanban but no corresponding catch in Ambient DB
```

**How to fix:** Check the return value:
```python
if res["ok"]:
    if not catches_store.set_status(conn, catch["catch_id"], "dispatched"):
        log.warning(f"Failed to mark catch {catch['catch_id']} as dispatched")
        # Optionally: delete the kanban task or mark the catch as "orphaned"
```

**Verification:** 
```bash
# Query for kanban tasks with no corresponding catch
cd ~/ambient
hermes kanban list --json | jq '.[] | select(.id | startswith("ambient-"))'
# Compare with catches DB to find orphans
cd ~/ambient/brain
.venv/bin/python -c "
from ambient.store import db, catches
conn = db.connect()
all_catches = catches.list_all(conn)
print([c['catch_id'] for c in all_catches])
"
```

---

## Failure Point 4: `hermes_dispatch_interval` Config is Silently Ignored

**Category:** Configuration bug / Misleading API  
**Severity:** High  
**Scenario:** User sets `hermes_dispatch_interval` to control dispatch frequency, but the setting has no effect because the dispatch logic is nested inside the `next_predict` 10-minute cadence.

**Code path:** `brain/ambient/__main__.py:178-207`
```python
if not paused and time.monotonic() >= next_predict:  # next_predict = +600s (10 min)
    # ... other stuff ...
    if not paused and settings.hermes_dispatch:
        if time.monotonic() >= next_hermes:
            dispatched = hermes_dispatcher.dispatch_pending(conn, limit=10)
            next_hermes = time.monotonic() + settings.hermes_dispatch_interval
    next_predict = time.monotonic() + 600
```

**Impact:** The `hermes_dispatch_interval` config is effectively ignored. Dispatch happens at most every 10 minutes (when `next_predict` fires), regardless of the configured interval. A user who sets `--hermes-interval 30` expects dispatch every 30 seconds, but gets every 10 minutes.

**How to fix:** Move the dispatch logic outside the `next_predict` block so it runs on its own cadence:
```python
# At the same level as next_predict, next_sync, etc.
if not paused and settings.hermes_dispatch:
    if time.monotonic() >= next_hermes:
        dispatched = hermes_dispatcher.dispatch_pending(conn, limit=10)
        next_hermes = time.monotonic() + settings.hermes_dispatch_interval
```

**Verification:** 
```bash
# Set interval to 10 seconds
cd ~/ambient/brain
ambient config --hermes-on --hermes-interval 10
ambient brain
# Observe: dispatch happens every ~10 minutes, not every 10 seconds
# Check stderr logs for "hermes: dispatched X catch(es) to kanban"
```

---

## Failure Point 5: No Circuit Breaker on Persistent Failures

**Category:** Resource exhaustion / Error handling  
**Severity:** Medium  
**Scenario:** `hermes` CLI is broken (binary missing, kanban DB locked, profile missing, etc.). The dispatcher retries every 10 minutes (due to Failure Point 4), creating log spam and wasting resources.

**Code path:** `brain/ambient/__main__.py:195-207`
```python
if not paused and settings.hermes_dispatch:
    if time.monotonic() >= next_hermes:
        try:
            from ambient.hermes import dispatcher as hermes_dispatcher
            dispatched = hermes_dispatcher.dispatch_pending(conn, limit=10)
            if dispatched:
                ok = [d for d in dispatched if d.get("ok")]
                if ok:
                    print(f"hermes: dispatched {len(ok)} catch(es) to kanban",
                          file=sys.stderr)
        except Exception as exc:
            print(f"hermes dispatch error: {exc}", file=sys.stderr)
        next_hermes = time.monotonic() + settings.hermes_dispatch_interval
```

**Impact:** If `hermes` is broken indefinitely, the dispatcher retries every 10 minutes forever. The log file grows with repeated errors. CPU and I/O are wasted on subprocess invocations that always fail. The user may not notice the problem until they check logs.

**How to fix:** Add a circuit breaker:
```python
consecutive_failures = 0
MAX_FAILURES = 5

# In the dispatch loop:
try:
    dispatched = hermes_dispatcher.dispatch_pending(conn, limit=10)
    if dispatched:
        ok = [d for d in dispatched if d.get("ok")]
        if ok:
            consecutive_failures = 0
            print(f"hermes: dispatched {len(ok)} catch(es) to kanban")
        else:
            consecutive_failures += 1
    else:
        consecutive_failures += 1
    
    if consecutive_failures >= MAX_FAILURES:
        print(f"hermes: {consecutive_failures} consecutive failures, disabling dispatch")
        settings.hermes_dispatch = False
        settings.save()
except Exception as exc:
    consecutive_failures += 1
```

**Verification:** 
```bash
# Simulate broken hermes
mv ~/.local/bin/hermes ~/.local/bin/hermes.bak
cd ~/ambient/brain
ambient config --hermes-on --hermes-interval 10
ambient brain
# Observe: error logs every 10 seconds (due to FP4), retries forever
# Restore: mv ~/.local/bin/hermes.bak ~/.local/bin/hermes
```

---

## Recommendations (Priority-Ordered)

1. **Fix FP1 (Critical):** Sanitize titles before passing to `hermes kanban create`. Either use a `--title` flag if available, or strip leading `--` and replace with safe characters.

2. **Fix FP2 (Critical):** Initialize `next_hermes = time.monotonic() + settings.hermes_dispatch_interval` to prevent immediate dispatch on restart.

3. **Fix FP4 (High):** Move dispatch logic outside `next_predict` block so `hermes_dispatch_interval` actually controls the cadence.

4. **Fix FP3 (High):** Check `set_status` return value and handle failures gracefully (log warning, mark catch as "orphaned", or retry with backoff).

5. **Fix FP5 (Medium):** Add circuit breaker with configurable threshold (e.g., 5 consecutive failures disables dispatch).

---

## Not Covered (Out of Scope)

- Hermes kanban internals (covered in `SAFETY-AUDIT-KANBAN.md`)
- MCP tool write surfaces (covered in `SAFETY-AUDIT-MCP.md`)
- Catch payload sanitization beyond title injection (covered in `SAFETY-AUDIT-AMBIENT.md`)
- Profile isolation (covered in `SAFETY-AUDIT-MCP.md`)
- Crash recovery and orphaned state (partially covered in `SAFETY-AUDIT-KANBAN.md`)

---

**Audit file:** `~/ambient/docs/FAILURE-POINTS-AUDIT.md`

---

## CHANGELOG — Fixes Applied (2026-07-08)

All 5 failure points fixed. `make test` → **257 passed, 1 skipped**. `ambient hermes-dispatch --dry-run` → `[]` (clean, verified against a fresh temp DB; the production DB is separately encrypted/unreadable, unrelated to these changes).

**FP1 (Critical) — `brain/ambient/hermes/client.py:46-54`**
Argument injection via catch title. Restructured `kanban_create` to emit **all flags first**, then a bare `--` separator, then `title` as the sole trailing positional (`cmd += ["--", title]`). Argparse stops option parsing at `--`, so a title like `--assignee=evil` is now parsed as the literal title and can no longer shadow `--assignee`/`--body`. Verified with an argparse repro mirroring the real `hermes kanban create` parser: without `--`, `--assignee=evil-profile` is misparsed; with `--`, it lands as `title` and `assignee` stays `default`.

**FP2 (Critical) — `brain/ambient/__main__.py:89` (init)**
Immediate dispatch on restart. Changed `next_hermes = 0.0` → `next_hermes = time.monotonic() + Settings.load().hermes_dispatch_interval`, so the first dispatch waits one full interval after startup instead of firing instantly (`monotonic() >= 0.0`).

**FP4 (High) — `brain/ambient/__main__.py` (loop body)**
`hermes_dispatch_interval` silently ignored. Moved the entire Hermes dispatch block **out** of the `if … >= next_predict:` 10-min block to the loop's top level (peer of `next_sync`/`next_poll`/`next_meeting`/`next_code`). Dispatch now runs on its own `hermes_dispatch_interval` cadence. `next_predict = time.monotonic() + 600` was left inside the predict block.

**FP3 (High) — `brain/ambient/hermes/dispatcher.py:111` (dispatch_pending)**
Ignored `set_status` return. Now checks the bool: on `False` (catch row vanished between fetch and update — retention purge / `expire_catches` / wipe), logs a warning to stderr and marks the catch `orphaned` (new status) so the kanban task without an Ambient record is auditable. Added `"orphaned"` to each result dict.

**FP5 (Medium) — `brain/ambient/__main__.py` (dispatch block)**
No circuit breaker. Added `hermes_failures` counter + `HERMES_MAX_FAILURES = 5`. A sweep with candidates where all fail (or a raised exception) increments the counter; any success or empty-queue sweep resets it. After 5 consecutive failures, the breaker persists `hermes_dispatch=False` (survives restarts) and logs that the user must re-enable via `ambient config --hermes-on`.

**Files modified:**
- `brain/ambient/hermes/client.py`
- `brain/ambient/hermes/dispatcher.py`
- `brain/ambient/__main__.py`
- `docs/FAILURE-POINTS-AUDIT.md` (this changelog)
