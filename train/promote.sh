#!/usr/bin/env bash
# Promote a STAGED twin adapter to the live one the twin serves. A deliberate human act.
#
# WHY THIS EXISTS: `run.sh` used to train directly into `train/adapters/` and kickstart the twin, so
# every nightly run promoted an unevaluated adapter with no rollback. Now training stages, and this is
# the only thing that promotes. It backs up first, so a bad promotion is one command to undo.
#
#   ./promote.sh              # swap staging -> live, back up the current live adapter, reload the twin
#   ./promote.sh --dry-run    # show exactly what would move, touch nothing
#   ./promote.sh --rollback   # restore the most recent backup
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
LIVE="$DIR/adapters"
STAGING="${AMBIENT_FT_STAGING:-$DIR/adapters.staging}"
STAMP="$(date '+%Y%m%d-%H%M%S')"
DRY=0
ROLLBACK=0
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --rollback) ROLLBACK=1 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown flag: $a" >&2; exit 2 ;;
  esac
done

_reload_twin() {
  echo "› reloading com.ambient.twin so it picks up the adapter…"
  launchctl kickstart -k "gui/$(id -u)/com.ambient.twin" 2>/dev/null || \
    echo "  (twin not loaded — nothing to reload)"
}

if [ "$ROLLBACK" = 1 ]; then
  # Newest backup wins. `ls -d` on the glob, sorted, last one.
  last="$(ls -d "$DIR"/adapters.bak-* 2>/dev/null | sort | tail -1 || true)"
  [ -n "$last" ] || { echo "no backup found under $DIR/adapters.bak-* — nothing to roll back to" >&2; exit 1; }
  echo "› rolling back: $last -> $LIVE"
  [ "$DRY" = 1 ] && { echo "  DRY RUN — nothing written"; exit 0; }
  rm -rf "$LIVE"
  cp -R "$last" "$LIVE"
  _reload_twin
  echo "Rolled back to $(basename "$last")."
  exit 0
fi

# Refuse rather than promote nothing. An empty staging dir means run.sh never finished.
[ -d "$STAGING" ] || { echo "no staged adapter at $STAGING — run ./run.sh first" >&2; exit 1; }
if ! ls "$STAGING"/*.safetensors >/dev/null 2>&1; then
  echo "staging dir $STAGING has no .safetensors — refusing to promote an empty adapter" >&2
  exit 1
fi

echo "› staged:  $STAGING"
ls -lh "$STAGING"/*.safetensors | awk '{print "    " $9, $5, $6, $7, $8}'
if [ -d "$LIVE" ] && ls "$LIVE"/*.safetensors >/dev/null 2>&1; then
  echo "› live:    $LIVE"
  ls -lh "$LIVE"/*.safetensors | awk '{print "    " $9, $5, $6, $7, $8}'
  echo "› backup:  $DIR/adapters.bak-$STAMP"
else
  echo "› live:    (none yet)"
fi

if [ "$DRY" = 1 ]; then
  echo
  echo "DRY RUN — nothing was written and the twin was not reloaded."
  exit 0
fi

if [ -d "$LIVE" ]; then
  cp -R "$LIVE" "$DIR/adapters.bak-$STAMP"
  rm -rf "$LIVE"
fi
cp -R "$STAGING" "$LIVE"
_reload_twin
echo
echo "Promoted. Backup at adapters.bak-$STAMP — undo with: ./promote.sh --rollback"
