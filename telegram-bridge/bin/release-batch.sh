#!/usr/bin/env bash
# release-batch.sh — explicitly release inflight batch(es) back to queued under flock.
# Lets a failing or aborting worker hand a batch back immediately (~5s pickup)
# instead of waiting for the 120s reclaim timeout.
# Usage: release-batch.sh <batch_id> [<batch_id> ...]
set -euo pipefail

QUEUE_DIR="${TELEGRAM_BRIDGE_QUEUE_DIR:-$HOME/workspace/telegram-bridge/queue}"
PENDING="$QUEUE_DIR/pending.json"
LOCK_FILE="$QUEUE_DIR/.queue.lock"

if [[ $# -eq 0 ]]; then
  echo "usage: release-batch.sh <batch_id> [...]" >&2
  exit 2
fi
[[ -s "$PENDING" ]] || exit 0

ids_json="$(printf '%s\n' "$@" | jq -R . | jq -s -c .)"
(
  flock -w 10 9
  tmp="$PENDING.tmp.$$"
  if jq --argjson ids "$ids_json" \
    '[.[] | if (.batch_id as $b | ($ids | index($b)) != null) then .status = "queued" | .woken_at = null else . end]' \
    "$PENDING" > "$tmp" 2>/dev/null; then
    mv "$tmp" "$PENDING"
    chmod 600 "$PENDING" 2>/dev/null || true
  else
    rm -f "$tmp"
    exit 1
  fi
) 9>"$LOCK_FILE"
