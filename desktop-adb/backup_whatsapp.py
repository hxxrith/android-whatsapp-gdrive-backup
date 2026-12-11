r"""
Universal Desktop (Windows/Linux/macOS) WhatsApp -> Google Drive Watermark Backup (ADB + rclone).
Zero Google Drive full-folder scanning (--no-traverse) and zero DriveFS cache usage.

Usage:
  python backup_whatsapp.py                            # All WhatsApp media folders since watermark
  python backup_whatsapp.py --images-only              # WhatsApp Images only
  python backup_whatsapp.py --remote "gdrive:MyBackup" # Custom rclone remote/folder
  python backup_whatsapp.py --since "2026-01-01 00:00:00"
  python backup_whatsapp.py --dry-run                  # Preview matching files without uploading
  python backup_whatsapp.py --delete-after             # Optional: delete verified uploaded files from phone
"""

import argparse
import datetime
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

CANDIDATE_PHONE_ROOTS = [
    "/sdcard/Android/media/com.whatsapp/WhatsApp/Media",
    "/sdcard/WhatsApp/Media",
    "/sdcard/Android/media/com.whatsapp.w4b/WhatsApp Business/Media",
]

IMAGES_ONLY_FOLDERS = ["WhatsApp Images"]
ALL_MEDIA_FOLDERS = [
    "WallPaper",
    "WhatsApp AI Media",
    "WhatsApp Animated Gifs",
    "WhatsApp Audio",
    "WhatsApp Backup Excluded Stickers",
    "WhatsApp Documents",
    "WhatsApp Images",
    "WhatsApp Profile Photos",
    "WhatsApp Stickers",
    "WhatsApp Video",
    "WhatsApp Video Notes",
    "WhatsApp Voice Notes",
]

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "logs"
STATE_FILE = BASE_DIR / "state.json"
DEFAULT_STAGE_DIR = Path(tempfile.gettempdir()) / "whatsapp_gdrive_stage"
DEFAULT_RCLONE_REMOTE = "gdrive:WhatsApp Media"
TAR_BATCH_SIZE = 150
SAFETY_BUFFER_SEC = 300


def log(msg: str, log_file: Path):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def parse_timestamp(ts_str: str) -> int:
    s = ts_str.strip()
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        dt = datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return int(dt.timestamp())


def epoch_to_local_iso(epoch: int) -> str:
    return datetime.datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data.get("last_cutoff_epoch"), (int, float)):
                return data
        except Exception:
            pass
    return {
        "last_cutoff_epoch": 0,
        "last_cutoff_iso": None,
        "last_run_iso": None,
        "last_uploaded_count": 0,
    }


def save_state(state: dict):
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(STATE_FILE)


def find_rclone() -> str:
    found = shutil.which("rclone")
    if found:
        return found
    if os.name == "nt":
        winget_root = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
        if winget_root.exists():
            for exe in winget_root.rglob("rclone.exe"):
                return str(exe)
    raise FileNotFoundError("rclone not found on PATH. Install rclone and configure your remote first.")


def adb_cmd(serial: str | None, *args: str) -> list[str]:
    cmd = ["adb"]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)
    return cmd


def check_adb_connected(serial: str | None) -> bool:
    try:
        proc = subprocess.run(adb_cmd(serial, "get-state"), capture_output=True, text=True, timeout=10)
        return proc.returncode == 0 and proc.stdout.strip() == "device"
    except Exception:
        return False


def detect_phone_media_root(serial: str | None, override: str | None) -> str:
    candidates = [override] if override else CANDIDATE_PHONE_ROOTS
    for path in candidates:
        proc = subprocess.run(
            adb_cmd(serial, "shell", f"[ -d {shlex.quote(path)} ] && echo OK"),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0 and "OK" in proc.stdout:
            return path
    raise FileNotFoundError(f"WhatsApp Media directory not found on device. Checked: {candidates}")


def list_new_phone_files(
    serial: str | None, phone_root: str, folder: str, cutoff_epoch: int
) -> tuple[int, list[tuple[str, int, int]]]:
    remote_dir = f"{phone_root}/{folder}"
    cmd = (
        f"if [ -d {shlex.quote(remote_dir)} ]; then "
        f"cd {shlex.quote(remote_dir)} && find . -type f -exec stat -c '%Y|%s|%n' {{}} +; "
        f"fi"
    )
    proc = subprocess.run(
        adb_cmd(serial, "shell", cmd), capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if proc.returncode != 0:
        raise RuntimeError(f"adb shell scan failed for {folder}: {proc.stderr.strip()}")

    total = 0
    matched = []
    for line in proc.stdout.splitlines():
        parts = line.strip().split("|", 2)
        if len(parts) != 3:
            continue
        mtime_s, sz_s, rel = parts
        try:
            mtime = int(mtime_s)
            sz = int(sz_s)
        except ValueError:
            continue
        rel = rel[2:] if rel.startswith("./") else rel
        if rel.endswith(".nomedia"):
            continue
        total += 1
        if mtime >= cutoff_epoch:
            matched.append((rel, sz, mtime))
    return total, matched


def pull_batch_tar(serial: str | None, phone_root: str, folder: str, batch_rels: list[str], dest_dir: Path) -> int:
    remote_dir = f"{phone_root}/{folder}"
    quoted = " ".join(shlex.quote(r) for r in batch_rels)
    remote_cmd = f"cd {shlex.quote(remote_dir)} && tar -cf - {quoted}"
    proc = subprocess.Popen(adb_cmd(serial, "exec-out", remote_cmd), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    extracted = 0
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
            for member in tf:
                if not member.isfile():
                    continue
                rel = member.name.lstrip("./")
                out_path = dest_dir / Path(rel)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                src_f = tf.extractfile(member)
                if src_f is None:
                    continue
                with open(out_path, "wb") as out_f:
                    shutil.copyfileobj(src_f, out_f, length=256 * 1024)
                try:
                    os.utime(out_path, (member.mtime, member.mtime))
                except OSError:
                    pass
                extracted += 1
    finally:
        proc.wait()
    return extracted


def delete_phone_batch(serial: str | None, phone_root: str, folder: str, batch_rels: list[str]) -> int:
    remote_dir = f"{phone_root}/{folder}"
    quoted = " ".join(shlex.quote(r) for r in batch_rels)
    remote_cmd = f"cd {shlex.quote(remote_dir)} && rm -f -- {quoted}"
    proc = subprocess.run(
        adb_cmd(serial, "shell", remote_cmd), capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    return proc.returncode


def upload_folder_rclone(
    rclone_exe: str, local_dir: Path, remote_base: str, folder: str, dry_run: bool, log_file: Path
) -> int:
    target = f"{remote_base.rstrip('/')}/{folder}"
    cmd = [
        rclone_exe,
        "copy",
        str(local_dir),
        target,
        "--no-traverse",
        "--transfers", "8",
        "--checkers", "16",
        "--drive-chunk-size", "64M",
        "--retries", "3",
        "--stats", "30s",
        "--stats-one-line",
    ]
    if dry_run:
        cmd.append("--dry-run")
    log(f"Running rclone (--no-traverse): {folder} -> {target}", log_file)
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.stdout.strip():
        log(proc.stdout.strip()[-1000:], log_file)
    if proc.stderr.strip():
        log(proc.stderr.strip()[-1000:], log_file)
    return proc.returncode


def main():
    parser = argparse.ArgumentParser(
        description="Universal watermark-based WhatsApp -> Google Drive backup (ADB + rclone --no-traverse)"
    )
    parser.add_argument("--remote", default=DEFAULT_RCLONE_REMOTE, help=f"rclone destination (default: {DEFAULT_RCLONE_REMOTE})")
    parser.add_argument("--serial", default=None, help="Specific ADB device serial (optional)")
    parser.add_argument("--phone-root", default=None, help="Override WhatsApp Media path on phone")
    parser.add_argument("--stage-dir", default=str(DEFAULT_STAGE_DIR), help="Temporary staging directory")
    parser.add_argument("--images-only", action="store_true", help="Back up WhatsApp Images only")
    parser.add_argument("--since", type=str, default=None, help="Override cutoff timestamp (e.g. '2026-01-01 00:00:00')")
    parser.add_argument("--dry-run", action="store_true", help="Preview matching files without pulling or uploading")
    parser.add_argument("--keep-stage", action="store_true", help="Keep staged files after upload")
    parser.add_argument("--delete-after", action="store_true", help="Delete files from phone after verified upload")
    args = parser.parse_args()

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / f"backup-{datetime.date.today().isoformat()}.log"
    stage_dir = Path(args.stage_dir)
    t0 = time.monotonic()
    log("=== WhatsApp Watermark Backup Starting ===", log_file)

    try:
        rclone_exe = find_rclone()
    except FileNotFoundError as e:
        log(f"ERROR: {e}", log_file)
        sys.exit(1)

    state = load_state()
    cutoff_epoch = parse_timestamp(args.since) if args.since else int(state["last_cutoff_epoch"])
    effective_cutoff = max(0, cutoff_epoch - SAFETY_BUFFER_SEC) if cutoff_epoch > 0 else 0
    if cutoff_epoch > 0:
        log(
            f"Cutoff watermark: {epoch_to_local_iso(cutoff_epoch)} "
            f"(effective with {SAFETY_BUFFER_SEC}s buffer: {epoch_to_local_iso(effective_cutoff)})",
            log_file,
        )
    else:
        log("Cutoff watermark: initial full scan (all files)", log_file)

    if not check_adb_connected(args.serial):
        log("No ADB device connected (USB or Wi-Fi). Skipping cleanly (watermark unchanged).", log_file)
        sys.exit(0)

    try:
        phone_root = detect_phone_media_root(args.serial, args.phone_root)
    except FileNotFoundError as e:
        log(f"ERROR: {e}", log_file)
        sys.exit(1)
    log(f"Detected phone WhatsApp Media root: {phone_root}", log_file)

    run_start_epoch = int(time.time())
    folders = IMAGES_ONLY_FOLDERS if args.images_only else ALL_MEDIA_FOLDERS
    total_uploaded = 0
    total_deleted = 0

    for folder in folders:
        total_phone, new_files = list_new_phone_files(args.serial, phone_root, folder, effective_cutoff)
        if not new_files:
            if total_phone > 0:
                log(f"{folder}: phone={total_phone}, new=0 (skipped)", log_file)
            continue

        new_mb = sum(sz for _, sz, _ in new_files) / (1024 ** 2)
        log(f"{folder}: phone={total_phone}, new={len(new_files)} ({new_mb:.2f} MB)", log_file)

        if args.dry_run:
            continue

        dest_dir = stage_dir / folder
        if dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        dest_dir.mkdir(parents=True, exist_ok=True)

        pulled = 0
        for i in range(0, len(new_files), TAR_BATCH_SIZE):
            batch = [x[0] for x in new_files[i : i + TAR_BATCH_SIZE]]
            pulled += pull_batch_tar(args.serial, phone_root, folder, batch, dest_dir)
        log(f"{folder}: pulled {pulled}/{len(new_files)} files to {dest_dir}", log_file)

        rc = upload_folder_rclone(rclone_exe, dest_dir, args.remote, folder, dry_run=False, log_file=log_file)
        if rc == 0:
            total_uploaded += pulled
            if args.delete_after:
                del_ok = True
                for i in range(0, len(new_files), TAR_BATCH_SIZE):
                    batch = [x[0] for x in new_files[i : i + TAR_BATCH_SIZE]]
                    if delete_phone_batch(args.serial, phone_root, folder, batch) != 0:
                        del_ok = False
                if del_ok:
                    total_deleted += len(new_files)
                    log(f"{folder}: deleted {len(new_files)} verified files from phone.", log_file)
                else:
                    log(f"WARNING: some phone deletions failed for {folder}.", log_file)

            if not args.keep_stage:
                shutil.rmtree(dest_dir, ignore_errors=True)
                log(f"{folder}: upload verified, cleaned staging folder.", log_file)
        else:
            log(f"ERROR: rclone copy failed for {folder} (rc={rc}); watermark NOT advanced, staging kept.", log_file)
            sys.exit(rc)

    if not args.dry_run:
        state["last_cutoff_epoch"] = run_start_epoch
        state["last_cutoff_iso"] = epoch_to_local_iso(run_start_epoch)
        state["last_run_iso"] = epoch_to_local_iso(int(time.time()))
        state["last_uploaded_count"] = total_uploaded
        save_state(state)
        log(f"Watermark advanced to: {state['last_cutoff_iso']}", log_file)

    elapsed = time.monotonic() - t0
    log(
        f"=== Backup Complete in {elapsed:.1f}s (uploaded={total_uploaded}, deleted={total_deleted}, dry_run={args.dry_run}) ===",
        log_file,
    )


if __name__ == "__main__":
    main()
