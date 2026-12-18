#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
umask 077

# Universal Termux Installer for WhatsApp -> Google Drive Auto-Backup
# Usage: bash install.sh [--enable-cleanup|--no-cleanup] [--sync-cron "0 2,14 * * *"] [--cleanup-cron "30 2 * * *"]

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BASE_DIR="$HOME/.wa-backup"
ENABLE_CLEANUP=0
SYNC_CRON="0 2,14 * * *"
CLEANUP_CRON="30 2 * * *"

while [ $# -gt 0 ]; do
  case "$1" in
    --enable-cleanup) ENABLE_CLEANUP=1 ;;
    --no-cleanup) ENABLE_CLEANUP=0 ;;
    --sync-cron) SYNC_CRON="$2"; shift ;;
    --cleanup-cron) CLEANUP_CRON="$2"; shift ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
  shift
done

echo "[1/5] Installing rclone and cronie..."
pkg update -y
pkg install -y rclone cronie

echo "[2/5] Installing scripts into $BASE_DIR..."
mkdir -p "$BASE_DIR/logs"
cp "$SCRIPT_DIR/sync.sh" "$BASE_DIR/sync.sh"
cp "$SCRIPT_DIR/cleanup_old.sh" "$BASE_DIR/cleanup_old.sh"
sed -i 's/\r$//' "$BASE_DIR/sync.sh" "$BASE_DIR/cleanup_old.sh"
chmod +x "$BASE_DIR/sync.sh" "$BASE_DIR/cleanup_old.sh"

if [ ! -f "$BASE_DIR/config.env" ]; then
  cp "$SCRIPT_DIR/config.env.example" "$BASE_DIR/config.env"
  sed -i 's/\r$//' "$BASE_DIR/config.env"
fi

echo "[3/5] Checking rclone Google Drive remote..."
if ! rclone listremotes | grep -q '^gdrive:$'; then
  echo "Creating a limited-scope 'gdrive:' remote..."
  rclone config create gdrive drive scope drive.file
fi

echo "[4/5] Configuring crontab and Termux:Boot..."
CRON_SYNC="$SYNC_CRON $BASE_DIR/sync.sh >> $BASE_DIR/logs/cron.log 2>&1"
CRON_CLEAN="$CLEANUP_CRON $BASE_DIR/cleanup_old.sh --apply >> $BASE_DIR/logs/cron.log 2>&1"

EXISTING="$(crontab -l 2>/dev/null | grep -v "$BASE_DIR/sync.sh" | grep -v "$BASE_DIR/cleanup_old.sh" || true)"
{
  [ -n "$EXISTING" ] && echo "$EXISTING"
  echo "$CRON_SYNC"
  if [ "$ENABLE_CLEANUP" -eq 1 ]; then echo "$CRON_CLEAN"; fi
} | crontab -

mkdir -p "$HOME/.termux/boot"
cat > "$HOME/.termux/boot/start-wa-backup-cron.sh" << 'EOF'
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
crond
EOF
chmod +x "$HOME/.termux/boot/start-wa-backup-cron.sh"

pkill crond 2>/dev/null || true
crond

echo "[5/5] Verifying setup..."
crontab -l
pgrep -a crond || true
"$BASE_DIR/sync.sh" --dry-run

echo "Done! Tip: Disable battery optimization for Termux & Termux:Boot, and open Termux:Boot once."
