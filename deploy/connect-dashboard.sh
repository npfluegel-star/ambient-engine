#!/usr/bin/env bash
# Point the device at your deployed dashboard and enable the (opt-in) push.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO/brain"

read -r -p "Dashboard URL (e.g. https://ambient-dashboard.<tailnet>.ts.net): " URL
read -r -p "INGEST_TOKEN (matches the dashboard env): " TOKEN
[ -n "$URL" ] && [ -n "$TOKEN" ] || { echo "URL and token are required." >&2; exit 1; }

uv run ambient sync --enable --url "$URL" --token "$TOKEN"
echo "› pushing once now…"
uv run ambient sync --now
echo "Done. The brain pushes the curated feed every ~5 min while online."
