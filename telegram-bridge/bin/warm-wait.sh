#!/usr/bin/env bash
# warm-wait.sh — block until a new queued batch lands, or time runs out.
# Uses flock on .queue.lock (shared with telegram-bridge.sh & ack-batch.sh)
# so claiming queued batches never races with landing or acking.
set -euo pipefail

WORKER_ID=""
IDLE_SECS=180
TOTAL_SECS=600
QUEUE_DIR="${HOME}/workspace/telegram-bridge/queue"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --worker-id) WORKER_ID="$2"; shift 2 ;;
    --idle-secs) IDLE_SECS="$2"; shift 2 ;;
    --total-secs) TOTAL_SECS="$2"; shift 2 ;;
    --queue-dir) QUEUE_DIR="$2"; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 1 ;;
  esac
done
[[ -n "$WORKER_ID" ]] || { echo "--worker-id is required" >&2; exit 1; }
[[ "$IDLE_SECS" =~ ^[0-9]+$ ]] && [[ "$TOTAL_SECS" =~ ^[0-9]+$ ]] || { echo "secs must be integers" >&2; exit 1; }

PENDING="$QUEUE_DIR/pending.json"
WARM="$QUEUE_DIR/warm.json"
LOCK_FILE="$QUEUE_DIR/.queue.lock"
mkdir -p "$QUEUE_DIR"
chmod 700 "$QUEUE_DIR" 2>/dev/null || true
[[ -s "$PENDING" ]] || { printf '%s' '[]' > "$PENDING.tmp.$$" && mv "$PENDING.tmp.$$" "$PENDING"; chmod 600 "$PENDING" 2>/dev/null || true; }

now_s="$(date +%s)"
started_at="$now_s"
if [[ -s "$WARM" ]]; then
  prev_id="$(jq -r '.worker_id // ""' "$WARM" 2>/dev/null || printf '')"
  prev_started="$(jq -r '.started_at // 0' "$WARM" 2>/dev/null || printf '0')"
  if [[ "$prev_id" == "$WORKER_ID" ]] && [[ "$prev_started" =~ ^[0-9]+$ ]] && (( prev_started > 0 )); then
    started_at="$prev_started"
  fi
fi

write_marker() {
  local ts="$1"
  printf '{"worker_id": "%s", "started_at": %s, "last_heartbeat": %s}' \
    "$WORKER_ID" "$started_at" "$ts" > "$WARM.tmp.$$" && mv "$WARM.tmp.$$" "$WARM"
  chmod 600 "$WARM" 2>/dev/null || true
}

remove_marker_if_mine() {
  if [[ -s "$WARM" ]]; then
    local cur; cur="$(jq -r '.worker_id // ""' "$WARM" 2>/dev/null || printf '')"
    if [[ "$cur" == "$WORKER_ID" ]]; then rm -f "$WARM"; fi
  fi
}

claim_queued() {
  local now="$1"
  local claimed
  claimed="$(
    (
      flock -w 10 9
      local found
      found="$(jq -c '[.[] | select(.status == "queued")]' "$PENDING" 2>/dev/null || printf '[]')"
      if [[ "$(printf '%s' "$found" | jq -r 'length')" == "0" ]]; then
        exit 1
      fi
      local tmp="$PENDING.tmp.$$"
      if jq --argjson now "$now" \
          '[.[] | if .status == "queued" then .status = "inflight" | .woken_at = $now else . end]' \
          "$PENDING" > "$tmp" 2>/dev/null; then
        mv "$tmp" "$PENDING"; chmod 600 "$PENDING" 2>/dev/null || true
      else
        rm -f "$tmp"; exit 1
      fi
      printf '%s\n' "$found"
    ) 9>"$LOCK_FILE"
  )" || return 1
  printf '%s\n' "$claimed"
  return 0
}

write_marker "$now_s"
call_start="$now_s"

while true; do
  now_s="$(date +%s)"
  write_marker "$now_s"
  if claimed="$(claim_queued "$now_s")"; then
    remove_marker_if_mine
    printf '%s\n' "$claimed"
    exit 0
  fi
  if (( now_s - started_at >= TOTAL_SECS )); then
    remove_marker_if_mine
    exit 3
  fi
  if (( now_s - call_start >= IDLE_SECS )); then
    remove_marker_if_mine
    exit 2
  fi
  sleep 1
done
