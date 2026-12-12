#!/usr/bin/env bash
# Shared power gate for the nightly launchd jobs (retrain, precompute).
#
# WHY THIS EXISTS: both wrappers used to `exit 0` the moment `pmset` didn't say "AC Power".
# That is a SILENT DROP — com.ambient.retrain skipped 20 consecutive nights and
# com.ambient.precompute 15, and the only trace was a stderr line nobody counted. The twin at
# :8771 was serving a 20-day-stale LoRA adapter as a result.
#
# The policy now is DEFER-AND-RETRY, never drop silently:
#   1. On AC              → run immediately.
#   2. On battery         → poll for AC for a bounded window (default 60 min) before giving up.
#   3. Still on battery   → count the deferral. After MAX_DEFERRALS consecutive nights, RUN ANYWAY
#                           (forced) — a stale model is a worse failure than one warm night.
#   4. Battery below the floor (default 30%) → defer even when forced, because being killed
#                           mid-write is worse than being late. This is the ONE case that can
#                           repeat, and it is logged loudly every single time.
#
# EVERY decision is appended to $STATE_DIR/power-decisions.log as a parseable line so the next
# audit can COUNT ran/deferred/forced instead of guessing. Nothing is ever skipped in silence.
#
# Usage:
#   source "<repo>/deploy/power-gate.sh"
#   if power_gate retrain; then ...do the work...; else exit 0; fi
#
# Tunables (env, all optional — defaults are the production values):
#   AMBIENT_POWER_STATE_DIR   default ~/Library/Logs/ambient
#   AMBIENT_POWER_WAIT_MINS   default 60   (0 disables the retry window)
#   AMBIENT_POWER_POLL_SECS   default 300
#   AMBIENT_MAX_DEFERRALS     default 2    (0 = force on the FIRST battery night — still subject to AMBIENT_BATT_FLOOR, so it is
#                          not 'always run'; a battery below the floor defers regardless)
#   AMBIENT_BATT_FLOOR        default 30   (percent)

_pg_state_dir() { echo "${AMBIENT_POWER_STATE_DIR:-$HOME/Library/Logs/ambient}"; }

_pg_log() {
  # _pg_log <job> <decision> <reason> <consecutive> [battery_pct]
  local dir; dir="$(_pg_state_dir)"
  mkdir -p "$dir" 2>/dev/null || true
  local line
  line="$(date '+%F %T') job=$1 decision=$2 reason=$3 consecutive_deferrals=$4 battery_pct=${5:-unknown}"
  echo "$line" >> "$dir/power-decisions.log" 2>/dev/null || true
  echo "$line" >&2
}

_pg_on_ac() { pmset -g batt 2>/dev/null | grep -q "AC Power"; }

_pg_batt_pct() {
  # Best-effort battery percentage; "unknown" if pmset can't tell us (e.g. a desktop).
  local pct
  pct="$(pmset -g batt 2>/dev/null | grep -Eo '[0-9]+%' | head -1 | tr -d '%')"
  [ -n "$pct" ] && echo "$pct" || echo "unknown"
}

power_gate() {
  local job="$1"
  local dir; dir="$(_pg_state_dir)"
  local counter_file="$dir/.power-deferrals-$job"
  local wait_mins="${AMBIENT_POWER_WAIT_MINS:-60}"
  local poll_secs="${AMBIENT_POWER_POLL_SECS:-300}"
  local max_defer="${AMBIENT_MAX_DEFERRALS:-2}"
  local floor="${AMBIENT_BATT_FLOOR:-30}"

  mkdir -p "$dir" 2>/dev/null || true
  local prior=0
  [ -f "$counter_file" ] && prior="$(cat "$counter_file" 2>/dev/null || echo 0)"
  case "$prior" in ''|*[!0-9]*) prior=0 ;; esac

  # 1. Already on AC — the common case.
  if _pg_on_ac; then
    echo 0 > "$counter_file" 2>/dev/null || true
    _pg_log "$job" ran on_ac_power 0 "$(_pg_batt_pct)"
    return 0
  fi

  # 2. On battery — poll for AC across a bounded window instead of bailing instantly.
  if [ "$wait_mins" -gt 0 ] 2>/dev/null && [ "$poll_secs" -gt 0 ] 2>/dev/null; then
    local deadline=$(( $(date +%s) + wait_mins * 60 ))
    _pg_log "$job" waiting "on_battery_polling_for_ac_up_to_${wait_mins}min" "$prior" "$(_pg_batt_pct)"
    while [ "$(date +%s)" -lt "$deadline" ]; do
      sleep "$poll_secs"
      if _pg_on_ac; then
        echo 0 > "$counter_file" 2>/dev/null || true
        _pg_log "$job" ran ac_power_returned_during_wait 0 "$(_pg_batt_pct)"
        return 0
      fi
    done
  fi

  # 3. Still on battery after the window. Decide: force, or defer one more night.
  local now=$(( prior + 1 ))
  local pct; pct="$(_pg_batt_pct)"

  if [ "$now" -gt "$max_defer" ] 2>/dev/null; then
    # We've already dropped enough nights. Run anyway — UNLESS the battery is too low to
    # survive the job, which is the only condition allowed to defer past the cap.
    if [ "$pct" != "unknown" ] && [ "$pct" -lt "$floor" ] 2>/dev/null; then
      echo "$now" > "$counter_file" 2>/dev/null || true
      _pg_log "$job" deferred "battery_below_floor_${floor}pct_FORCE_BLOCKED_night_${now}" "$now" "$pct"
      return 1
    fi
    echo 0 > "$counter_file" 2>/dev/null || true
    _pg_log "$job" forced "ran_on_battery_after_${prior}_deferrals_exceeded_max_${max_defer}" 0 "$pct"
    return 0
  fi

  echo "$now" > "$counter_file" 2>/dev/null || true
  _pg_log "$job" deferred "on_battery_night_${now}_of_${max_defer}_before_force" "$now" "$pct"
  return 1
}
