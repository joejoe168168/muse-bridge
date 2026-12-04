#!/usr/bin/env bash
# doctor.sh — one-command preflight & runtime health check for telegram-muse-bridge.
# Exit codes: 0 = healthy, 1 = warnings (degraded), 2 = critical error.
set -euo pipefail

OFFLINE=0
BASE_DIR="${TELEGRAM_BRIDGE_DIR:-$HOME/workspace/telegram-bridge}"
HELPER="${TELEGRAM_BOT_HELPER:-$HOME/workspace/custom-connectors/custom.telegram-bot/bin/telegram_bot.py}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --offline) OFFLINE=1; shift ;;
    --base-dir) BASE_DIR="$2"; shift 2 ;;
    --helper) HELPER="$2"; shift 2 ;;
    *) echo "usage: doctor.sh [--offline] [--base-dir <dir>] [--helper <path>]" >&2; exit 2 ;;
  esac
done

warns=0
errs=0
ok()   { printf '[OK]   %s\n' "$1"; }
warn() { printf '[WARN] %s\n' "$1"; warns=$((warns + 1)); }
err()  { printf '[ERR]  %s\n' "$1"; errs=$((errs + 1)); }

# 1. Required tools
for bin in python3 jq flock bash; do
  if command -v "$bin" >/dev/null 2>&1; then
    ok "binary found: $bin"
  else
    err "missing required binary: $bin"
  fi
done

# 2. Config validation & permissions
CFG="$BASE_DIR/config.json"
if [[ -s "$CFG" ]]; then
  if jq empty "$CFG" 2>/dev/null; then
    ok "config.json is valid JSON"
  else
    err "config.json is invalid JSON: $CFG"
  fi
  perm="$(stat -c '%a' "$CFG" 2>/dev/null || stat -f '%Lp' "$CFG" 2>/dev/null || echo '')"
  if [[ -n "$perm" && "$perm" != "600" ]]; then
    warn "config.json permissions are $perm (recommended: 600)"
  fi
else
  warn "config.json not found at $CFG"
fi

# 3. Queue & heartbeat inspection
PENDING="$BASE_DIR/queue/pending.json"
HEARTBEAT="$BASE_DIR/queue/heartbeat.json"
if [[ -s "$PENDING" ]]; then
  q_cnt="$(jq '[.[] | select(.status == "queued" or .status == "PENDING")] | length' "$PENDING" 2>/dev/null || echo -1)"
  i_cnt="$(jq '[.[] | select(.status == "inflight" or .status == "PROCESSING")] | length' "$PENDING" 2>/dev/null || echo -1)"
  if [[ "$q_cnt" == "-1" ]]; then
    err "pending.json is unreadable or corrupt"
  else
    ok "queue status: queued=$q_cnt inflight=$i_cnt"
  fi
else
  ok "queue status: empty (pending.json not created yet)"
fi

if [[ -s "$HEARTBEAT" ]]; then
  hb_ts="$(jq -r '.ts // 0' "$HEARTBEAT" 2>/dev/null || echo 0)"
  now_s="$(date +%s)"
  age=$((now_s - hb_ts))
  if (( age >= 1800 )); then
    warn "heartbeat stale (${age}s ago)"
  else
    ok "heartbeat fresh (${age}s ago)"
  fi
else
  warn "no heartbeat.json yet (bridge has not polled)"
fi

# 3a. Fail-Closed unknown_senders check (prevents silent "playing dead")
UNK_FILE="$BASE_DIR/queue/unknown_senders.json"
if [[ -s "$UNK_FILE" ]]; then
  u_cnt="$(jq 'length' "$UNK_FILE" 2>/dev/null || echo 0)"
  if [[ "$u_cnt" =~ ^[0-9]+$ ]] && (( u_cnt > 0 )); then
    u_keys="$(jq -r 'keys | join(", ")' "$UNK_FILE" 2>/dev/null || true)"
    warn "$u_cnt sender(s)/group(s) dropped by Fail-Closed router ($u_keys) — inspect queue/unknown_senders.json"
  fi
fi

# 3b. Latency summary (if metrics.jsonl exists)
METRICS_FILE="$BASE_DIR/queue/metrics.jsonl"
METRICS_BIN="$BASE_DIR/bin/metrics.py"
if [[ -s "$METRICS_FILE" && -f "$METRICS_BIN" ]]; then
  msum="$(python3 "$METRICS_BIN" --metrics-file "$METRICS_FILE" summary --window 50 2>/dev/null || true)"
  if [[ -n "$msum" ]]; then ok "latency (last 50): $msum"; fi
fi

# 4. Live Telegram get-me probe (skipped with --offline)
if (( OFFLINE == 0 )); then
  if [[ -f "$HELPER" ]]; then
    if out="$(python3 "$HELPER" get-me 2>/dev/null)" && [[ "$(printf '%s' "$out" | jq -r '.ok // false')" == "true" ]]; then
      uname="$(printf '%s' "$out" | jq -r '.result.username // "unknown"')"
      ok "Telegram API reachable (@$uname)"
    else
      err "Telegram get-me probe failed"
    fi
  else
    err "helper script not found: $HELPER"
  fi
fi

if (( errs > 0 )); then
  echo "SUMMARY: FAIL ($errs error(s), $warns warning(s))"
  exit 2
elif (( warns > 0 )); then
  echo "SUMMARY: DEGRADED (0 errors, $warns warning(s))"
  exit 1
else
  echo "SUMMARY: HEALTHY"
  exit 0
fi
