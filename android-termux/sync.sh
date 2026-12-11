#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

# Universal Android WhatsApp Media -> Google Drive Watermark Auto-Backup (Termux + rclone)
# Zero Google Drive full-folder scanning (--no-traverse + rolling timestamp watermark).
# Zero local staging storage required.

BASE_DIR="$HOME/.wa-backup"
LOG_DIR="$BASE_DIR/logs"
STATE_FILE="$BASE_DIR/last_cutoff.epoch"
LOCK_FILE="$BASE_DIR/sync.lock"
CONFIG_FILE="$BASE_DIR/config.env"

# Defaults (can be overridden in ~/.wa-backup/config.env)
RCLONE_REMOTE="gdrive:WhatsApp Media"
SRC_DIR=""
TRANSFERS=6
CHECKERS=8
CHUNK_SIZE="32M"
SAFETY_BUFFER_SEC=300

[ -f "$CONFIG_FILE" ] && source "$CONFIG_FILE"

mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/sync-$(date +%F).log"

log() {
  printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" | tee -a "$LOG_FILE"
}

cleanup() {
  rm -f "$LOCK_FILE"
  command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock || true
}

detect_whatsapp_dir() {
  if [ -n "$SRC_DIR" ] && [ -d "$SRC_DIR" ]; then
    echo "$SRC_DIR"
    return 0
  fi
  for candidate in \
    "/sdcard/Android/media/com.whatsapp/WhatsApp/Media" \
    "/sdcard/WhatsApp/Media" \
    "/sdcard/Android/media/com.whatsapp.w4b/WhatsApp Business/Media"; do
    if [ -d "$candidate" ]; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

if [ -f "$LOCK_FILE" ]; then
  OLD_PID="$(cat "$LOCK_FILE" 2>/dev/null || true)"
  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    log "Another sync is already running (PID $OLD_PID). Exiting."
    exit 0
  fi
fi
echo $$ > "$LOCK_FILE"
trap cleanup EXIT

command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock || true

RESOLVED_SRC="$(detect_whatsapp_dir || true)"
if [ -z "$RESOLVED_SRC" ] || [ ! -r "$RESOLVED_SRC" ]; then
  log "ERROR: WhatsApp Media folder not found or not readable. Run 'termux-setup-storage' and grant storage permission."
  exit 1
fi

RUN_START="$(date +%s)"
MAX_AGE_ARGS=()
if [ -f "$STATE_FILE" ]; then
  LAST_CUTOFF="$(tr -d '[:space:]' < "$STATE_FILE")"
  case "$LAST_CUTOFF" in
    ''|*[!0-9]*) LAST_CUTOFF="" ;;
  esac
  if [ -n "$LAST_CUTOFF" ]; then
    AGE_SEC=$(( RUN_START - LAST_CUTOFF + SAFETY_BUFFER_SEC ))
    [ "$AGE_SEC" -lt 600 ] && AGE_SEC=600
    MAX_AGE_ARGS=(--max-age "${AGE_SEC}s")
  fi
fi

DRY_FLAG=""
if [ "${1:-}" = "--dry-run" ]; then
  DRY_FLAG="--dry-run"
fi

log "=== WhatsApp Auto-Backup Starting (src=$RESOLVED_SRC, filter=${MAX_AGE_ARGS[*]:-full-initial}, dry=${DRY_FLAG:-no}) ==="

set +e
rclone copy "$RESOLVED_SRC" "$RCLONE_REMOTE" \
  --no-traverse \
  "${MAX_AGE_ARGS[@]}" \
  --exclude "*.nomedia" \
  --exclude ".Statuses/**" \
  --exclude ".Links/**" \
  --exclude ".Shared/**" \
  --transfers "$TRANSFERS" \
  --checkers "$CHECKERS" \
  --drive-chunk-size "$CHUNK_SIZE" \
  --retries 3 \
  --low-level-retries 5 \
  --stats 30s \
  --stats-one-line \
  --log-file "$LOG_FILE" \
  --log-level INFO \
  $DRY_FLAG
RC=$?
set -e

if [ "$RC" -eq 0 ]; then
  if [ -z "$DRY_FLAG" ]; then
    echo "$RUN_START" > "$STATE_FILE"
    log "=== Backup Complete (exit 0). Watermark advanced to $RUN_START ==="
  else
    log "=== Dry-Run Complete (exit 0). Watermark unchanged ==="
  fi
else
  log "ERROR: rclone exited with code $RC. Watermark NOT advanced; will retry next schedule."
fi

find "$LOG_DIR" -name 'sync-*.log' -mtime +14 -delete 2>/dev/null || true
exit "$RC"
