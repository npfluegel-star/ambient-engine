# Changelog

## Round 6 — Ambient×Hermes dispatch audit (2026-07-08)

Round-6 audit of the Round-5 fixes. One new failure point, one messaging
inaccuracy, and three test-coverage gaps.

### FP6 — Pause→resume flushes the dispatch backlog (the FP2 flush, by another door)
- `hermes/dispatcher.py` / `__main__.py`: the Round-5 `rearm_next_hermes` guarded the
  enable edge and interval change but NOT pause→resume. While paused, the dispatch
  block is skipped, so `next_hermes` is never reset — a pause longer than one interval
  leaves the deadline in the past, and the instant capture resumes dispatch fires
  immediately and flushes the whole backlog with no review window (exactly the FP2
  bug via the pause path). Fix: `rearm_next_hermes` now folds `paused` in — dispatch
  is "active" only when enabled AND not paused, and the inactive→active edge
  (enable OR resume) re-arms one full interval out. `__main__` tracks
  `prev_hermes_paused` and threads `was_paused`/`paused` through.

### Breaker reason accuracy
- `__main__.py`: the breaker-trip reason said "N consecutive dispatch failures", but
  `count_failures` counts per-catch — a single sweep of ≥5 failing catches trips it.
  The reason now reads "N dispatch failure(s) (threshold M)" with the real count.

### Test coverage (test_hermes_dispatcher.py, +7)
- FP6: resume edge re-arms one interval; pause freezes the deadline; a paused
  interval-change is a no-op; steady active-unpaused doesn't creep the deadline.
- P3c robustness (previously untested): `breaker_status` coerces a valid-JSON
  non-object (list/null) to the healthy default, and survives truncated/corrupt JSON.
- Interval clamp (previously untested): `Settings.load` clamps a hand-edited
  non-positive `hermes_dispatch_interval` to `MIN_HERMES_INTERVAL` on read.

**Verification:** `make test` → 280 passed, 1 skipped (was 273; +7 new).

### Audited-clean (no change needed)
- `count_failures` race: dispatch + counting run sequentially in the loop thread;
  `hermes_failures` is loop-local, the surface API thread only reads `breaker_status`.
- Orphan-record idempotency: the catch row is gone, so it is never re-listed and
  the `hermes_orphan` audit row is written at most once.
- `record_breaker_trip` shared `.tmp`: single-writer (only the brain loop trips), and
  `tmp.replace()` is atomic, so no torn read from the surface thread.
- `/hermes-health` auth: loopback-bound like the rest of the surface API (and less
  sensitive than the existing unauthenticated `/wipe`); no new exposure.

## Round 5 — Ambient×Hermes dispatch hardening (2026-07-08)

Fixes for the five net-new failure points in `docs/FAILURE-POINTS-AUDIT-ROUND5.md`,
plus the "built-but-unwired" ambient-worker routing the audit flagged as the single
most important live risk.

### P0 — Wire dispatch to the locked-down ambient-worker profile (CRITICAL)
- `hermes/client.py`: `kanban_create` now accepts `initial_status` ("blocked" |
  "running") and `max_runtime` (e.g. "5m"), emitting `--initial-status` /
  `--max-runtime` (verified against `hermes kanban create --help`).
- `hermes/dispatcher.py`: dispatch now routes to `assignee="ambient-worker"` with
  `initial_status="blocked"` and `max_runtime="5m"`. Cards land PARKED for review
  and time-boxed — nothing runs until the user promotes the card off the blocked
  column. Previously every card went to the `default` profile, ready to run.

### P1/P2 — Enable-edge & interval re-arm (FP2)
- `hermes/dispatcher.py`: new pure `rearm_next_hermes(...)`. On the `False→True`
  enable edge (the normal `--hermes-on` toggle while the loop is running) the timer
  arms one full interval out instead of flushing the whole backlog against a stale
  (past) deadline. An interval change re-arms cleanly relative to `now`; a steady
  enabled state leaves the deadline untouched.
- `__main__.py`: tracks `prev_hermes_dispatch` / `prev_hermes_interval` and re-arms
  before the due-check each tick.

### P3 — Circuit-breaker correctness & visibility (FP4)
- `hermes/dispatcher.py`: new pure `count_failures(...)` — per-catch failure
  counting. The counter resets ONLY on a fully-clean sweep (≥1 candidate, all ok),
  so a *degraded* hermes that lands one card and fails the rest each sweep still
  trips the breaker. An empty queue leaves the counter untouched.
- `hermes/dispatcher.py`: a failed dispatch now marks the catch `dispatch_failed`
  (P3a) instead of leaving it `new`. `engine/learn.py: expire_catches` documents and
  preserves the exclusion of `dispatch_failed`/`dispatched` — a card hermes couldn't
  create a task for is no longer silently expired to `ignored` at 6h, which had
  poisoned the precision/quality flywheel. A recovered hermes retries `dispatch_failed`
  catches next sweep.
- `hermes/dispatcher.py`: `record_breaker_trip` / `clear_breaker_trip` /
  `breaker_status` write/clear/read a status file
  (`<dataDir>/hermes_breaker_tripped.json`) with timestamp + reason (P3c).
  `surface/api.py` exposes it at `GET /hermes-health` so the menubar can tell the
  user dispatch was auto-disabled instead of the trip being invisible.

### FP1 — Durable orphan records
- `hermes/dispatcher.py`: when a catch row has vanished before the dispatch outcome
  is recorded, the orphan is now written to `mcp_audit` (`tool='hermes_orphan'`),
  which survives the missing row and is queryable via `ambient audit`. The old code
  wrote `status='orphaned'` back to the already-missing row — a no-op that produced
  false confidence, not auditability.

### P4 — Targeted config write (FP3)
- `config.py`: new `update_field(key, value)` — atomic single-field merge that
  preserves every other field on disk. The breaker now flips `hermes_dispatch=False`
  via `update_field` instead of `Settings.save()` (which serialised the whole object
  and could clobber a concurrent edit such as the user's `--pause`, a real
  kill-switch regression).

### P5 — Test coverage
- `brain/tests/test_hermes_dispatcher.py` (new, 16 tests): argv `--` guard + P0
  flags, ambient-worker/blocked routing, dispatch_failed status + non-expiry +
  retry, durable orphan record, enable-edge/interval/steady/disabled re-arm, per-catch
  breaker counting + degraded-sweep trip, breaker status-file round-trip, and the
  config-clobber / missing-config cases.

### Also fixed
- `__main__.py`: `ambient hermes-dispatch` (non-dry) called the nonexistent
  `dispatcher.run` → `AttributeError`; now calls `dispatch_pending`.

**Verification:** `make test` → 273 passed, 1 skipped (was 257; +16 new).
`ambient hermes-dispatch --dry-run` and the non-dry path both run clean against a
fresh store.
