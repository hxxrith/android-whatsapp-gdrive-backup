# Android WhatsApp → Google Drive Fast Auto-Backup

Lightweight, universal, zero-Drive-scan incremental WhatsApp Media backup and automatic retention cleanup for **any Android device** using **[rclone](https://rclone.org/)**.

## Key Features
- **Works on any Android device (Android 10–15+):** Auto-detects modern (`/sdcard/Android/media/com.whatsapp/WhatsApp/Media`), legacy (`/sdcard/WhatsApp/Media`), and WhatsApp Business paths.
- **Fast `--no-traverse` + rolling watermark:** Only scans and uploads files modified since the last successful backup — never lists tens of thousands of old files on Google Drive.
- **Safe 7-day retention cleanup (optional):** Uses `rclone move --min-age 7d --no-traverse`, deleting local files **only after verifying they exist on Google Drive**, and never touching manually saved Gallery folders (`/sdcard/Pictures/WhatsApp`, `/sdcard/DCIM/WhatsApp`).
- **Two deployment modes:**
  1. **Autonomous On-Device (`android-termux/`)** — Runs directly on Android via Termux + `rclone` + `cronie` + Termux:Boot (no PC needed, zero staging storage).
  2. **Desktop ADB (`desktop-adb/`)** — Runs from Windows, Linux, or macOS via ADB + `rclone` (zero phone background apps, zero Google Drive Desktop cache).

---

## Option 1: Autonomous On-Device Android (Termux)

### Prerequisites
1. Install **[Termux](https://f-droid.org/packages/com.termux/)** and **[Termux:Boot](https://f-droid.org/packages/com.termux.boot/)** from F-Droid (or GitHub Releases).
2. In Android Settings, disable battery optimization for both **Termux** and **Termux:Boot**.
3. Open Termux and grant storage access:
   ```bash
   termux-setup-storage
   ```

### Install
```bash
pkg install -y git
git clone https://github.com/hxxrith/android-whatsapp-gdrive-backup.git
cd android-whatsapp-gdrive-backup/android-termux
bash install.sh
```

By default, `install.sh`:
- Installs `rclone` and `cronie`
- Prompts `rclone config` if `gdrive:` remote is not configured yet
- Schedules incremental backup at **02:00 & 14:00 daily** (`~/.wa-backup/sync.sh`)
- Schedules 7-day verified retention cleanup at **02:30 daily** (`~/.wa-backup/cleanup_old.sh`)
- Configures `~/.termux/boot/start-wa-backup-cron.sh` so `crond` starts automatically after reboot

### Customization
Edit `~/.wa-backup/config.env` to change `RCLONE_REMOTE`, `RETENTION_AGE` (e.g. `7d`, `14d`, `30d`), `SRC_DIR`, or `TRANSFERS`.
Pass `--no-cleanup` to `install.sh` if you only want backups without local deletion.

---

## Option 2: Desktop ADB (Windows / Linux / macOS)

### Prerequisites
- Python 3.9+, `adb` (Android Platform Tools), and `rclone` configured with a `gdrive:` remote.
- USB Debugging (or Wireless Debugging) enabled on your Android device.

### Usage
```bash
# Preview files to upload without modifying anything
python desktop-adb/backup_whatsapp.py --dry-run

# Run live incremental backup
python desktop-adb/backup_whatsapp.py

# Custom remote or starting date
python desktop-adb/backup_whatsapp.py --remote "gdrive:WhatsApp Media" --since "2026-01-01 00:00:00"

# Optional: delete verified uploaded files from phone
python desktop-adb/backup_whatsapp.py --delete-after
```

On Windows, register a silent daily Task Scheduler job:
```powershell
powershell -ExecutionPolicy Bypass -File .\desktop-adb\register_windows_task.ps1 -Time "22:00"
```

## License
MIT
