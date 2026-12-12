#!/usr/bin/env bash
# Nightly batch precompute — run the BIG model overnight (free when nobody's waiting)
# to cache the day's briefing narrative. Prefers AC (the 14B/MoE cold-load is heavy), but
# NEVER silently drops a night: see deploy/power-gate.sh — it polls for AC, and forces the run
# after AMBIENT_MAX_DEFERRALS consecutive battery nights. This wrapper previously exited 0 on
# battery, which dropped 15 consecutive nights of briefing precompute.
# Run by the com.ambient.precompute LaunchAgent at ~3am, before retrain.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
# launchd gives a minimal PATH that lacks uv (~/.local/bin) — add it.
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"

# shellcheck source=./power-gate.sh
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


if ! power_gate precompute; then
  # Deferred, and the decision is already recorded in power-decisions.log for the next audit.
  exit 0
fi

echo "$(date '+%F %T'): precomputing today's big-model artifacts…" >&2
( cd "$REPO/brain" && uv run ambient precompute )
echo "$(date '+%F %T'): precompute done" >&2
