# Catch / Trigger Redesign (v2)

_Rewrite of `brain/ambient/engine/triggers.py` + `learn.py`. Goal: take the catch
system from ~11% precision (mostly noise) to a small set of catches that are
actually worth the user's attention._

## 1. The problem, measured

Ground truth from the live catch database:

- **11% precision** — 22 acted / 197 resolved catches. ~90% of what surfaced was
  garbage; another slice was correct-but-useless.
- **Two reactive triggers dominated the volume**: `meeting_reentry` and
  `entity_reentry`. They fired every time focus returned to an entity — telling
  the user things he already knew ("Back on Acme"), at second/minute granularity.
- **The `kind` column was never populated.** All 84 entities were `kind="unknown"`.
  The resolver stamps `'unknown'` on create and never revisits it, so **no trigger
  could tell a deal from an app from a system process.** Every proactive trigger
  fired on *any* `entity_id`, including apps, one-off window titles, and junk.
- **`GENERIC_ENTITIES` was applied only at the surfacing layer**, not inside the
  triggers — so the noise was generated first and filtered (partly) later.
- **The grading loop punished good catches.** `learn.expire_catches` marks anything
  untouched in 6h as `ignored`, and precision counted `ignored` as full noise. A
  glanceable morning digest that the user *read but didn't click* looked identical to
  spam, so sensitivity got floored and the useful triggers were suppressed.

Root causes, distilled:

1. **No entity typing** — the gate that should exist (`kind`) was dead.
2. **Too many triggers (24)**, several purely reactive and inherently low-signal.
3. **No frequency caps** — a backlog (e.g. cold deals) could flood the queue.
4. **Activation bars too low** — thresholds fired on thin evidence.
5. **A grading model that couldn't tell "read and ignored" from "actively rejected."**

## 2. Design principles

1. **Fewer, higher-signal triggers.** 24 → **8**. Each is a distinct, defensible
   reason to interrupt.
2. **Entity-kind gating.** Proactive deal/relationship triggers fire **only on real
   work entities**. Everything else (apps, system, one-off titles) is gated out.
3. **Frequency caps.** Per-trigger rolling-24h ceilings so no single trigger can
   flood the queue; digests are self-capped by once-per-period dedup keys.
4. **Higher activation thresholds.** More engagement / longer silence before a catch.
5. **Propose-only.** Every catch suggests a *draft* for the user to approve; the brain
   never sends or writes externally.
6. **Weighted learning.** Distinguish an active 👎 from a passive non-click.

### Fixing the dead `kind` column

`entities.py` now classifies entities from **evidence** (`infer_kind`), and
`backfill_kinds` persists it (called at the top of `scan_periodic`):

| kind | evidence | treated as |
|------|----------|-----------|
| `generic` | name on `GENERIC_ENTITIES` (apps/domains/self) | **noise — gated out** |
| `deal` | appears in your calendar (title / attendees / linked event) | **work** |
| `project` | recurring engagement across ≥3 distinct days | **work** |
| `company`/`person` | explicit stored kind (seeded/LLM) | **work** |
| `unknown` | a one-off title we can't corroborate | **noise — gated out** |

`is_work_entity()` is the single gate the proactive triggers call. The insight:
**a real work entity has external corroboration** — it shows up in your calendar,
your CRM, or sustained multi-day attention. A title seen once is almost certainly
a doc name, a website, or an app substring — not a deal.

## 3. New trigger taxonomy (8)

| # | trigger | cadence | gate / cap | replaces (v1) |
|---|---------|---------|------------|---------------|
| 1 | `meeting_prep` | ~60s | real meeting (entity or ≥1 attendee); cap 12/24h | meeting_prep |
| 2 | `daily_briefing` | ~10m | after 7am, active today; 1/day | briefing |
| 3 | `daily_review` | ~10m | after 6pm, active today; 1/day | evening |
| 4 | `weekly_review` | ~10m | Mon after 7am; 1/week | weekly_review **+ ship_log + prompt_review + calibration_scorecard** |
| 5 | `follow_up` | ~10m | work-entity; cap 3/24h | owed_followup + person_followup |
| 6 | `relationship_drift` | ~10m | work-entity; raised bars; cap 3/24h | cold_entity + zombie_deal + person_drift |
| 7 | `owed_reply` | ~10m | `comms_radar` on; cap 5/24h | owed_reply |
| 8 | `decision_review` | ~10m | after 7am; cap 2/24h | decision_review |

**Deleted outright** (the noise engines and low-signal extras):
`meeting_reentry`, `entity_reentry`, `routine`, `dropped_thread`, `affinity_draft`,
`workflow_offer`, `code_stuck`, `code_resume`, `ship_log`, `prompt_review`,
`project_digest`, `decision_prompt`, `calibration_scorecard`.

Notes:

- **The per-tick reactive scan is now a deliberate no-op.** `scan(conn, now)`
  returns `[]`. Nothing is worth surfacing at second granularity; keeping the hot
  path silent *is* the fix. (Signature preserved — `__main__.py` still calls it.)
- **`dropped_thread` became a field, not a catch.** "What you left open" is computed
  live inside the daily digests (`_open_threads`, kind-gated) instead of firing its
  own noisy stream.
- **Monday is consolidated.** v1 fired up to four separate Monday catches; v2 fires
  one `weekly_review`.
- **Raised bars.** `COLD_MIN_EVENTS` 25→40, `COLD_DAYS` 10→14, `ZOMBIE_MIN_EVENTS`
  50→60, `ZOMBIE_STALE_DAYS` 14→21, `PERSON_MIN_MEETINGS` 3→4.

### Frequency caps

`CAPS` (rolling 24h, enforced by `_quota`): `meeting_prep` 12, `follow_up` 3,
`relationship_drift` 3, `owed_reply` 5, `decision_review` 2. Radar triggers rank
candidates **oldest/most-overdue first** and emit only up to the remaining quota, so
the top few surface and the rest follow as the user clears them — never a backlog dump.

## 4. New grading model (`learn.py`)

The weighted signal that drives tuning (`quality`), separating the three outcomes by
how much they actually tell us:

```
acted     = +1.0   strong positive — you engaged
dismissed = −1.0   strong negative — you actively rejected it (👎 note = gold)
ignored   = −0.25  weak negative — auto-expired; a non-click is NOT proof of noise
quality   = clamp01( (acted − 1.0·dismissed − 0.25·ignored) / total )
```

`update_tuning` now nudges each trigger's sensitivity from `quality` (not raw
acted-rate): `quality < 0.15` → tighten (`×0.8`), `quality > 0.40` → loosen toward 1.
Bounds unchanged (`[0.3, 1.0]`), reversible, min-sample gated.

- `precision()` (raw acted-rate) is **kept** — it's the cold-start relevance signal
  in `catches.insert` and a human-readable metric. `quality()` is the new tuning
  driver. `learn.summary()` reports both.
- Why it matters: a glanceable digest read-but-not-clicked scores `quality ≈ 0.06`
  under the new model instead of `0.0` — it survives instead of being suppressed,
  while an actively-dismissed trigger floors to `0.0` and gets tightened. Same
  acted-rate, opposite treatment. (See `test_quality_separates_active_dismissal…`.)

## 5. Migration path (old → new)

- **Schema:** none required. `entities.kind` already exists; `backfill_kinds`
  populates it in place on the running brain (first `scan_periodic` tick).
- **In-flight catches:** historical rows with retired trigger names remain valid.
  `precision`/`quality` aggregate over *whatever* triggers appear in the DB, so old
  catches keep contributing to their own retirement; nothing needs deleting.
- **Tuning `meta`:** old per-trigger sensitivities are harmless (keys just go unused).
  New keys default to `1.0`.
- **Hermes dispatch:** `DISPATCHABLE_TRIGGERS` updated to the new actionable set
  (`meeting_prep`, `follow_up`, `relationship_drift`, `owed_reply`,
  `decision_review`).
- **Contracts preserved:** `scan` / `scan_meetings` / `scan_periodic` signatures and
  the `dedup_key` contract are unchanged, so `__main__.py` and the surface API need
  no edits.
- **Settings:** `relationship_radar` (people cadence) and `comms_radar` (owed replies)
  still gate their features OFF by default — unchanged.

## 6. Expected effect

- Volume collapses: the two highest-volume triggers (`meeting_reentry`,
  `entity_reentry`) are gone, and every survivor is kind-gated + capped.
- What remains is either **time-anchored and glanceable** (the three digests) or
  **actionable and externally-grounded** (prep, follow-up, drift, owed-reply,
  decision-review) — each carrying a propose-only draft prompt.
- The learning loop now protects the useful digests instead of starving them.

Target: **~90% noise → ~10%**, and the useful catches actually useful.
