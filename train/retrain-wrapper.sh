#!/usr/bin/env bash
# WEEKLY user-twin retrain (Sundays 04:00; nightly until 2026-07-29 — ~25 new episodes/day against a
# 1,787 corpus is a 1.4% nightly delta, which does not justify a fine-tune every night).
# Trains to a STAGING adapter; promotion is a separate human act (train/promote.sh).
# Original note: Prefers AC (training on battery drains + heats), but NEVER silently
# drops a night: see deploy/power-gate.sh — it polls for AC, and forces the run after
# AMBIENT_MAX_DEFERRALS consecutive battery nights. This wrapper previously exited 0 on battery,
# which dropped 20 consecutive nights and left the twin serving a 20-day-stale adapter.
# Run by the com.ambient.retrain LaunchAgent at ~4am.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$DIR/.." && pwd)"
# launchd gives a minimal PATH that lacks uv (~/.local/bin) — add it.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"

# shellcheck source=../deploy/power-gate.sh
source "$REPO/deploy/power-gate.sh"

# --- power policy, tuned to the user's ACTUAL pattern (set 2026-07-29) -------------------------------
# Measured: precompute and retrain each skipped 29 CONSECUTIVE nights (Jul 1 -> Jul 29) on
# "on battery". The detection was never wrong — `pmset` is correct, and the jobs fired at 03:12 and
# 04:01, i.e. the machine was AWAKE at the scheduled time and genuinely unplugged. So:
#   * polling 60 minutes for AC is pure sleep: he is not going to plug in at 3am.
#   * deferring 2 nights before forcing means the first real run would be ~Aug 1, and the twin at
#     :8771 has already been serving a Jul 20 LoRA adapter for 9 days.
# Force on the first battery night instead. AMBIENT_BATT_FLOOR still blocks a forced run below 30%,
# so the machine is protected; that guard is the reason this is safe rather than reckless.
# To revert to the cautious defaults: delete these two lines.
export AMBIENT_MAX_DEFERRALS="${AMBIENT_MAX_DEFERRALS:-0}"
export AMBIENT_POWER_WAIT_MINS="${AMBIENT_POWER_WAIT_MINS:-0}"


if ! power_gate retrain; then
  # Deferred, and the decision is already recorded in power-decisions.log for the next audit.
  exit 0
fi

echo "$(date '+%F %T'): retraining the user-twin…" >&2
bash "$DIR/run.sh"
# Deliberately NOT reloading the twin (changed 2026-07-29). run.sh now trains into
# train/adapters.staging/ and never touches the live adapter, so there is nothing new to load — and
# reloading is exactly the old behaviour that promoted an unevaluated adapter every night with no
# rollback. Promotion is now a human act.
echo "$(date '+%F %T'): retrain done — adapter STAGED, live twin untouched." >&2
echo "$(date '+%F %T'): promote with: cd $DIR && ./promote.sh   (--dry-run to preview)" >&2
