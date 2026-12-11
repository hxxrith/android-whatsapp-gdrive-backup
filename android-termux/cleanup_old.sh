#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

# Universal Android WhatsApp Media Retention Cleanup (Termux + rclone)
# Uses `rclone move --min-age <RETENTION_AGE> --no-traverse`:
# ONLY deletes local files older than RETENTION_AGE AFTER verifying they exist on Google Drive.
# Never touches manually saved Gallery folders (/sdcard/Pictures/WhatsApp, /sdcard/DCIM/WhatsApp).

BASE_DIR="$HOME/.wa-backup"
LOG_DIR="$BASE_DIR/logs"
LOCK_FILE="$BASE_DIR/sync.lock"
CONFIG_FILE="$BASE_DIR/config.env"

RCLONE_REMOTE="gdrive:WhatsApp Media"
SRC_DIR=""
RETENTION_AGE="7d"
TRANSFERS=6
CHECKERS=8
CHUNK_SIZE="32M"

[ -f "$CONFIG_FILE" ] && source "$CONFIG_FILE"

mkdir -p "$LOG_DIR"
LOG_FILE="$LOG_DIR/cleanup-$(date +%F).log"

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
    log "Sync/cleanup already running (PID $OLD_PID). Skipping."
    exit 0
  fi
fi
echo $$ > "$LOCK_FILE"
trap cleanup EXIT

command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock || true

RESOLVED_SRC="$(detect_whatsapp_dir || true)"
if [ -z "$RESOLVED_SRC" ] || [ ! -r "$RESOLVED_SRC" ]; then
  log "ERROR: WhatsApp Media folder not found or not readable."
  exit 1
fi

DRY_FLAG=""
if [ "${1:-}" = "--dry-run" ]; then
  DRY_FLAG="--dry-run"
fi

log "=== WhatsApp Retention Cleanup Starting (src=$RESOLVED_SRC, min-age=$RETENTION_AGE, dry=${DRY_FLAG:-no}) ==="

set +e
rclone move "$RESOLVED_SRC" "$RCLONE_REMOTE" \
  --no-traverse \
  --min-age "$RETENTION_AGE" \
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
  log "=== Retention Cleanup Complete (exit 0, dry=${DRY_FLAG:-no}) ==="
else
  log "ERROR: rclone move exited with code $RC. Unverified files kept safely on device."
fi

find "$LOG_DIR" -name 'cleanup-*.log' -mtime +14 -delete 2>/dev/null || true
exit "$RC"
