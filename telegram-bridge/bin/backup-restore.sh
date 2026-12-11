#!/usr/bin/env bash
# backup-restore.sh — zero-credential workspace memory backup & incremental restore (v2.1.0).
#
# Archives config.json, state/, archive/, ambient/, and transcripts/ (excluding
# lock/tmp files; Bot Tokens live in Muse Vault and are NEVER included).
# Default restore mode is incremental (--merge): never overwrites existing local files.
#
# Usage:
#   backup-restore.sh backup  --out <backup.tar.gz> [--base-dir <dir>]
#   backup-restore.sh restore --in  <backup.tar.gz> [--base-dir <dir>] [--merge|--overwrite]
set -euo pipefail

CMD="${1:-}"
shift || true
BASE_DIR="${TELEGRAM_BRIDGE_DIR:-$HOME/workspace/telegram-bridge}"
ARCHIVE_PATH=""
MODE="merge"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out|--in) ARCHIVE_PATH="$2"; shift 2 ;;
    --base-dir) BASE_DIR="$2"; shift 2 ;;
    --merge) MODE="merge"; shift ;;
    --overwrite) MODE="overwrite"; shift ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "$CMD" || -z "$ARCHIVE_PATH" ]]; then
  echo "usage: backup-restore.sh backup --out <file.tar.gz> | restore --in <file.tar.gz> [--merge|--overwrite]" >&2
  exit 2
fi

if [[ "$CMD" == "backup" ]]; then
  mkdir -p "$(dirname "$ARCHIVE_PATH")"
  items=()
  for rel in config.json state archive ambient transcripts; do
    [[ -e "$BASE_DIR/$rel" ]] && items+=("$rel")
  done
  if [[ ${#items[@]} -eq 0 ]]; then
    echo '{"ok": false, "error": "nothing_to_backup"}'
    exit 1
  fi
  tar -czf "$ARCHIVE_PATH" \
    --exclude='*.lock' --exclude='*.tmp.*' --exclude='keepers' \
    -C "$BASE_DIR" "${items[@]}"
  chmod 600 "$ARCHIVE_PATH" 2>/dev/null || true
  sz="$(stat -c '%s' "$ARCHIVE_PATH" 2>/dev/null || stat -f '%z' "$ARCHIVE_PATH" 2>/dev/null || echo 0)"
  printf '{"ok": true, "mode": "backup", "out": "%s", "bytes": %s, "items": %d}\n' "$ARCHIVE_PATH" "$sz" "${#items[@]}"
  exit 0
fi

if [[ "$CMD" == "restore" ]]; then
  [[ -f "$ARCHIVE_PATH" ]] || { echo '{"ok": false, "error": "archive_not_found"}'; exit 1; }
  mkdir -p "$BASE_DIR"
  chmod 700 "$BASE_DIR" 2>/dev/null || true
  # --skip-old-files already makes existing files a no-op; any other tar error
  # (empty, corrupt or foreign archive) must fail the restore, not report ok.
  if ! tar -tzf "$ARCHIVE_PATH" >/dev/null 2>&1; then
    echo '{"ok": false, "error": "archive_unreadable"}'
    exit 1
  fi
  if [[ "$MODE" == "merge" ]]; then
    tar -xzf "$ARCHIVE_PATH" --skip-old-files -C "$BASE_DIR"
  else
    tar -xzf "$ARCHIVE_PATH" -C "$BASE_DIR"
  fi
  find "$BASE_DIR" -maxdepth 3 -type f \( -name '*.json' -o -name '*.jsonl' -o -name '*.md' \) -exec chmod 600 {} + 2>/dev/null || true
  printf '{"ok": true, "mode": "%s", "base_dir": "%s"}\n' "$MODE" "$BASE_DIR"
  exit 0
fi

echo "unknown command: $CMD" >&2
exit 2
