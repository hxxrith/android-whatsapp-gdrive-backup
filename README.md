# Android WhatsApp → Google Drive Fast Auto-Backup

Lightweight, universal, zero-Drive-scan incremental WhatsApp Media backup and optional retention cleanup for **any Android device** using **[rclone](https://rclone.org/)**.

## Key Features
- **Works on any Android device (Android 10–15+):** Auto-detects modern (`/sdcard/Android/media/com.whatsapp/WhatsApp/Media`), legacy (`/sdcard/WhatsApp/Media`), and WhatsApp Business paths.
- **Fast `--no-traverse` + rolling watermark:** Only scans and uploads files modified since the last successful backup — never lists tens of thousands of old files on Google Drive.
- **Safe 7-day retention cleanup (optional):** Uses `rclone move --min-age 7d --no-traverse --checksum`, deleting local files **only after verifying they exist on Google Drive**, and never touching manually saved Gallery folders (`/sdcard/Pictures/WhatsApp`, `/sdcard/DCIM/WhatsApp`).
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
- Authorizes a new limited-scope `gdrive:` remote if one is not configured yet
- Schedules incremental backup at **02:00 & 14:00 daily** (`~/.wa-backup/sync.sh`)
- Keeps deletion disabled by default; `--enable-cleanup` opts in to 7-day retention cleanup at **02:30 daily**.
- Configures `~/.termux/boot/start-wa-backup-cron.sh` so `crond` starts automatically after reboot

### Customization
Edit `~/.wa-backup/config.env` to change `RCLONE_REMOTE`, `RETENTION_AGE` (e.g. `7d`, `14d`, `30d`), `SRC_DIR`, or `TRANSFERS`.
Run `cleanup_old.sh --dry-run` to preview the optional retention step. Only an explicit `--apply` enables deletion; it requires a direct Google Drive remote.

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

```

On Windows, register a silent daily Task Scheduler job:
```powershell
powershell -ExecutionPolicy Bypass -File .\desktop-adb\register_windows_task.ps1 -Time "22:00"
```

## License
MIT

## Backup safety

Desktop runs never delete phone originals. Old invocations with `--delete-after` now exit with an error before connecting.
Desktop copies stop before advancing the watermark if the phone scan, archive manifest, or rclone copy fails.
Use `--since` with a known-good date to rescan after a suspected older partial backup; manual and images-only scans do not advance the global watermark.
Files whose names cannot be staged safely across supported filesystems cause a fail-closed run; rename them on the device and retry.

New Google Drive remotes use the limited `drive.file` scope. Existing remotes are not changed automatically.
If you previously authorized full Drive access, set up a new limited-scope remote/destination, verify a test backup and restore, then revoke the old authorization when you no longer need it.
With this scope rclone cannot see files created by a different client or uploaded through Drive itself. Keep existing backups until migration is verified.

### Migrating an existing scheduled job

A GitHub update does not replace scripts that are already installed or update the existing schedule. In PowerShell, inspect the registered command without changing anything:

```powershell
(Get-ScheduledTask -TaskName 'WhatsApp_Daily_GDrive_Backup' -TaskPath '\').Actions |
    Select-Object Execute, Arguments, WorkingDirectory
```

If it contains `--delete-after`, disable the old job in Task Scheduler before letting it run again. Run the updated registration script from the updated checkout (`.\desktop-adb\register_windows_task.ps1`) without `-DeleteAfter`. Preserve your intended schedule and `-Remote` and any `-ImagesOnly` setting. The helper replaces the task with the same name; verify that the new action points to the updated `backup_whatsapp.py` and no longer contains `--delete-after` before running it. If the job is still disabled after replacement, re-enable it only after these checks. Do not use an older copy of the registration script.

Before relying on the schedule, copy one small, non-sensitive test file from the phone through the updated backup, restore it from Drive into a separate temporary folder using the same authorized remote, and confirm that the restored file opens and matches the original. Keep the original on the phone.

For Termux, check for a pre-existing cleanup job without changing anything:

```bash
crontab -l | grep -F 'cleanup_old.sh'
```

If that prints an active legacy line, use `crontab -e` to comment out that line only; keep the `sync.sh` entries and unrelated jobs. The updated copy job does not need any cleanup job. Leave cleanup disabled during migration and restore verification.
