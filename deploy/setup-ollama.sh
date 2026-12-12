#!/usr/bin/env bash
# Install + start Ollama and pull Ambient's local models, then verify. Idempotent.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOST="http://127.0.0.1:11434"
EMBED_MODEL="${AMBIENT_EMBED_MODEL:-nomic-embed-text}"
# Tiered reasoning models: SMALL = frequent cheap classification, BIG = accurate
# on-demand generation (CRM drafts, prompt rewrites). See brain/ambient/config.py.
REASON_MODEL_SMALL="${AMBIENT_REASON_MODEL_SMALL:-qwen2.5:7b}"
REASON_MODEL_BIG="${AMBIENT_REASON_MODEL_BIG:-qwen2.5:14b}"

if ! command -v ollama >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    echo "› installing Ollama via Homebrew…"
    brew install ollama
  else
    echo "Homebrew not found. Install Ollama from https://ollama.com/download" >&2
    exit 1
  fi
fi

# KV-cache quantization + flash attention shrink the per-token cache, freeing RAM for
# model weights on the 18GB machine. These are read by the Ollama DAEMON, so set them
# where it launches. brew-managed services don't inherit shell env → use launchctl setenv
# (covers the brew plist); also export for the `ollama serve` fallback below.
export OLLAMA_FLASH_ATTENTION=1
export OLLAMA_KV_CACHE_TYPE="${OLLAMA_KV_CACHE_TYPE:-q8_0}"
launchctl setenv OLLAMA_FLASH_ATTENTION 1 2>/dev/null || true
launchctl setenv OLLAMA_KV_CACHE_TYPE "$OLLAMA_KV_CACHE_TYPE" 2>/dev/null || true

# Restart any brew-managed Ollama so it picks up the new env (no-op if not brew-managed).
brew services restart ollama 2>/dev/null || true

if ! curl -fsS "$HOST/api/tags" >/dev/null 2>&1; then
  echo "› starting Ollama service…"
  brew services start ollama 2>/dev/null || (ollama serve >/tmp/ollama.log 2>&1 &)
  for _ in $(seq 1 30); do
    curl -fsS "$HOST/api/tags" >/dev/null 2>&1 && break
    sleep 1
  done
fi

echo "› pulling models ($EMBED_MODEL, $REASON_MODEL_SMALL, $REASON_MODEL_BIG) — this can take a while…"
ollama pull "$EMBED_MODEL"
ollama pull "$REASON_MODEL_SMALL"
ollama pull "$REASON_MODEL_BIG"

echo "› verifying via the brain…"
( cd "$REPO/brain" && uv run python -c "
from ambient.llm import ollama_client
ollama_client.reset_cache()
ok = ollama_client.available()
vec = ollama_client.embed('hello ambient') if ok else None
print('available:', ok)
print('embed dims:', len(vec) if vec else None)
assert ok and vec, 'Ollama not responding as expected'
" )

echo
echo "Ollama ready. Ambient picks it up automatically within ~5 min, or restart"
echo "the brain now to use it immediately: make uninstall-agents && make install-agents"
