#!/usr/bin/env bash
# prune-media.sh — remove downloaded Telegram media older than N days (default 14).
# Usage: prune-media.sh [--days 14] [--media-dir <dir>] [--dry-run]
set -euo pipefail

DAYS=14
MEDIA_DIR="${TELEGRAM_BRIDGE_MEDIA_DIR:-$HOME/workspace/telegram-bridge/media}"
DRY_RUN=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --days) DAYS="$2"; shift 2 ;;
    --media-dir) MEDIA_DIR="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    *) echo "usage: prune-media.sh [--days 14] [--media-dir <dir>] [--dry-run]" >&2; exit 2 ;;
  esac
done

[[ "$DAYS" =~ ^[0-9]+$ ]] || { echo "--days must be an integer" >&2; exit 2; }
if [[ ! -d "$MEDIA_DIR" ]]; then
  printf '{"deleted": 0, "freed_bytes": 0, "dry_run": %s}\n' "$( (( DRY_RUN == 1 )) && echo true || echo false )"
  exit 0
fi

deleted=0
freed=0
while IFS= read -r -d '' f; do
  sz="$(stat -c '%s' "$f" 2>/dev/null || stat -f '%z' "$f" 2>/dev/null || echo 0)"
  if (( DRY_RUN == 0 )); then
    rm -f "$f"
  fi
  deleted=$((deleted + 1))
  freed=$((freed + sz))
done < <(find "$MEDIA_DIR" -type f -mtime +"$DAYS" -print0 2>/dev/null)

printf '{"deleted": %d, "freed_bytes": %d, "dry_run": %s}\n' \
  "$deleted" "$freed" "$( (( DRY_RUN == 1 )) && echo true || echo false )"
