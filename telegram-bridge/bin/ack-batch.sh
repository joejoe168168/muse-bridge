#!/usr/bin/env bash
# ack-batch.sh — mark Telegram bridge batches as handled under flock.
# Usage: ack-batch.sh <batch_id> [<batch_id> ...]
set -euo pipefail

QUEUE_DIR="${TELEGRAM_BRIDGE_QUEUE_DIR:-$HOME/workspace/telegram-bridge/queue}"
PENDING="$QUEUE_DIR/pending.json"
LOCK_FILE="$QUEUE_DIR/.queue.lock"

if [[ $# -eq 0 ]]; then
  echo "usage: ack-batch.sh <batch_id> [...]" >&2
  exit 2
fi
[[ -s "$PENDING" ]] || exit 0

ids_json="$(printf '%s\n' "$@" | jq -R . | jq -s -c .)"
(
  flock -w 10 9
  tmp="$PENDING.tmp.$$"
  if jq --argjson ids "$ids_json" \
    '[.[] | select(.batch_id as $b | ($ids | index($b)) == null)]' \
    "$PENDING" > "$tmp" 2>/dev/null; then
    mv "$tmp" "$PENDING"
    chmod 600 "$PENDING" 2>/dev/null || true
  else
    rm -f "$tmp"
    exit 1
  fi
) 9>"$LOCK_FILE"
