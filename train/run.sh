#!/usr/bin/env bash
# End-to-end local LoRA fine-tune of Ambient's behavioral corpus, on Apple MLX.
# Fully on-device: no API key, no data leaves the Mac. Re-run as the corpus grows.
#
# STAGING, NOT PROMOTION (changed 2026-07-29). This script used to train straight into
# `train/adapters/` — the path com.ambient.twin serves — then kickstart the twin, and only THEN run
# `twin-eval`, whose failure it swallowed with `|| echo`. So the comment claiming the eval "gates
# promotion" was false in the only way that matters: the adapter was already live before it was
# measured, with no rollback. A bad run silently degraded the twin until the next night.
#
# Now it trains to `train/adapters.staging/` and stops. It cannot touch what the twin serves, and it
# does not restart anything. Promotion is a deliberate act:
#
#     cd train && ./promote.sh          # backs up the live adapter, then swaps staging in
#
# No elaborate eval gate here on purpose — the twin is a parked project (~25 new episodes/day against
# a 1,787 corpus is a 1.4% nightly delta), so hardening its promotion path would be over-engineering
# something nobody uses. What it needs is to be unable to break itself, which this is.
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
MODEL="${AMBIENT_FT_MODEL:-mlx-community/Llama-3.2-3B-Instruct-4bit}"
ITERS="${AMBIENT_FT_ITERS:-200}"
DATA="$DIR/data"
LIVE="$DIR/adapters"
STAGING="${AMBIENT_FT_STAGING:-$DIR/adapters.staging}"

mkdir -p "$STAGING"

echo "› exporting fresh corpus from the engine…"
( cd "$DIR/../brain" && uv run ambient export-training >/dev/null )

echo "› converting corpus -> MLX train/valid/test…"
( cd "$DIR" && uv run python prepare.py )

echo "› LoRA fine-tuning $MODEL for $ITERS iters into STAGING (local, on-device)…"
( cd "$DIR" && uv run mlx_lm.lora \
    --model "$MODEL" --train --data "$DATA" \
    --iters "$ITERS" --batch-size 1 --num-layers 4 \
    --adapter-path "$STAGING" --steps-per-report 25 \
    --steps-per-eval 100 --save-every 200 --max-seq-length 1024 )

echo "› smoke generation against the STAGED adapter (the live twin is untouched)…"
( cd "$DIR" && uv run mlx_lm.generate --model "$MODEL" --adapter-path "$STAGING" \
    --max-tokens 16 --temp 0.0 \
    --prompt $'In a few words, name the user\x27s activity from this on-screen context.\nApp: Terminal\nContext: claude code review · ambient brain · git commit\nActivity:' )

# Deliberately NOT done here, and this is the whole point of the change:
#   * no `launchctl kickstart com.ambient.twin`  — the running twin keeps its known-good adapter
#   * no write to $LIVE                          — nothing can degrade what is being served
#   * no twin-eval                               — it could never gate anything from this position

echo
echo "Done. STAGED adapter: $STAGING"
echo "Live adapter (untouched): $LIVE"
echo
echo "To evaluate the staged adapter without promoting it:"
echo "  cd train && uv run mlx_lm.generate --model $MODEL --adapter-path adapters.staging --prompt '...'"
echo "To promote it:"
echo "  cd train && ./promote.sh"
