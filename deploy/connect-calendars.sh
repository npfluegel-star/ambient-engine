#!/usr/bin/env bash
# Guided read-only calendar connect (Outlook + Google). Validates prerequisites
# and runs the OAuth flows. See SETUP.md §3 for the one-time cloud-app setup.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
DATA="${AMBIENT_DATA_DIR:-$HOME/Library/Application Support/Ambient}"
cd "$REPO/brain"

echo "Ambient — connect calendars (read-only)"
echo

# --- Google ---
GJSON="$DATA/google_client.json"
if [ -f "$GJSON" ]; then
  echo "› Google: client JSON found → starting browser auth"
  uv run ambient auth google || echo "  google auth did not complete"
else
  echo "› Google: missing $GJSON"
  echo "  Create an OAuth 'Desktop app' client (SETUP.md §3) and save the JSON there,"
  echo "  then re-run. Skipping Google for now."
fi
echo

# --- Microsoft 365 ---
read -r -p "Microsoft 365 — Azure application (client) id [blank to skip]: " MS_CLIENT || MS_CLIENT=""
if [ -n "${MS_CLIENT}" ]; then
  read -r -p "Azure directory (tenant) id: " MS_TENANT || MS_TENANT=""
  uv run ambient auth ms --client-id "$MS_CLIENT" --tenant "$MS_TENANT" \
    || echo "  microsoft auth did not complete"
else
  echo "› Microsoft: skipped."
fi

echo
echo "Connector status:"
uv run ambient status 2>/dev/null \
  | python3 -c "import sys,json;print('  ', json.load(sys.stdin)['connectors'])" || true
echo "A connected calendar starts feeding meeting-aware catches within ~5 min."
