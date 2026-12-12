# Ambient — local LoRA fine-tuning

Turns the behavioral corpus the engine collects (`ambient export-training` →
`training.jsonl`) into a **LoRA adapter** that bakes *your* patterns into a local
model — using **Apple MLX**, fully on-device (no API key, nothing leaves the Mac).

## What it learns
Two skills from the corpus:
- **Activity labeling** — on-screen context → a short action ("reviewing a PR").
- **Catch relevance** — a proposed nudge → useful / not useful (from your acted/ignored outcomes).

## Run an end-to-end pass
```sh
make finetune          # from repo root  (or: bash train/run.sh)
```
This exports a fresh corpus, converts it to `train/data/{train,valid,test}.jsonl`,
LoRA-fine-tunes a small base model, and test-generates with the adapter.
Output adapter: `train/adapters/`.

Knobs (env): `AMBIENT_FT_MODEL` (default `mlx-community/Llama-3.2-1B-Instruct-4bit`),
`AMBIENT_FT_ITERS` (default 200).

## Use the adapter
```sh
cd train && uv run mlx_lm.generate --model "$AMBIENT_FT_MODEL" \
  --adapter-path adapters --prompt "App: Terminal\nContext: ...\nActivity:"
```
Fuse into a standalone model with `uv run mlx_lm.fuse`.

## Reality / how it grows
Quality scales with corpus size. Early on (tens–low-hundreds of labeled
sessions) the adapter is a proof-of-pipeline, not a smart model. Re-run as the
engine accumulates labeled sessions + catch outcomes (days/weeks of use) and the
adapter genuinely learns how you work. The pipeline is the destination the corpus
feeds; the engine keeps filling it.
