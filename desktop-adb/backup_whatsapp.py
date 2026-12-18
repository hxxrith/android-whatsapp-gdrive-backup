r"""
Universal Desktop (Windows/Linux/macOS) WhatsApp -> Google Drive Watermark Backup (ADB + rclone).
Zero Google Drive full-folder scanning (--no-traverse) and zero DriveFS cache usage.

Usage:
  python backup_whatsapp.py                            # All WhatsApp media folders since watermark
  python backup_whatsapp.py --images-only              # WhatsApp Images only
  python backup_whatsapp.py --remote "gdrive:MyBackup" # Custom rclone remote/folder
  python backup_whatsapp.py --since "2026-01-01 00:00:00"
  python backup_whatsapp.py --dry-run                  # Preview matching files without uploading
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


def safe_relative_path(path: str) -> str:
    """Require a portable relative path before writing any staged file."""
    if path.startswith("./"):
        path = path[2:]
    devices = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    devices.update(p + n for p in ("COM", "LPT") for n in "123456789¹²³")
    for part in path.split("/"):
        if (not part or part in {".", ".."} or part.endswith((".", " "))
                or part.split(".", 1)[0].rstrip().upper() in devices
                or any(c in '<>:"\\|?*' or ord(c) < 32 or ord(c) == 127
                       or 0xD800 <= ord(c) <= 0xDFFF for c in part)):
            raise ValueError(f"Unsafe or non-portable path: {path!r}")
    return path


def parse_phone_listing(raw: bytes, cutoff: int, folder: str) -> tuple[int, list[tuple[str, int, int]]]:
    marker = b"WA_SCAN_OK\0"
    if not raw.endswith(marker):
        raise ValueError(f"Incomplete phone scan for {folder}")
    raw = raw[:-len(marker)]
    if not raw:
        return 0, []
    if not raw.endswith(b"\0"):
        raise ValueError(f"Invalid phone scan payload for {folder}")
    matched = []
    seen = set()
    total = 0
    for record in raw[:-1].decode("utf-8").split("\0"):
        timestamp, length, name = record.split("|", 2)
        mtime, size = int(timestamp), int(length)
        if size < 0 or not name.startswith("./"):
            raise ValueError(f"Invalid phone scan record for {folder}")
        if name.rsplit("/", 1)[-1] == ".nomedia":
            continue
        total += 1
        if mtime >= cutoff:
            path = safe_relative_path(name)
            if path in seen:
                raise ValueError(f"Duplicate phone path: {path!r}")
            seen.add(path)
            matched.append((path, size, mtime))
    return total, matched


def copy_staged_archive(stream, expected: dict[str, tuple[int, int]], dest: Path) -> int:
    root = dest.resolve(strict=True)
    seen = set()
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            path = safe_relative_path(member.name)
            if not member.isfile() or path in seen or expected.get(path) != (member.size, member.mtime):
                raise ValueError(f"Unexpected or changed archive entry: {path!r}")
            out = root.joinpath(*path.split("/"))
            out.resolve().relative_to(root)
            out.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            if source is None:
                raise ValueError(f"Unreadable archive entry: {path!r}")
            with source, out.open("xb") as target:
                shutil.copyfileobj(source, target, length=256 * 1024)
            os.utime(out, (member.mtime, member.mtime))
            seen.add(path)
    if seen != expected.keys():
        raise ValueError(f"Incomplete archive: received {len(seen)} of {len(expected)} files")
    return len(seen)


def list_new_phone_files(
    serial: str | None, phone_root: str, folder: str, cutoff_epoch: int
) -> tuple[int, list[tuple[str, int, int]]]:
    remote_dir = f"{phone_root}/{folder}"
    scan = (
        'for path do '
        'meta=$(stat -c "%Y|%s" "$path") || exit 1; '
        'printf "%s|%s\\000" "$meta" "$path" || exit 1; '
        'done'
    )
    cmd = (
        f"if [ -d {shlex.quote(remote_dir)} ]; then "
        f"cd {shlex.quote(remote_dir)} && find . -type f -exec sh -c {shlex.quote(scan)} sh {{}} +; "
        r"fi && printf 'WA_SCAN_OK\000'"
    )
    proc = subprocess.run(adb_cmd(serial, "exec-out", cmd), capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ADB phone scan failed for {folder} (exit {proc.returncode})")
    return parse_phone_listing(proc.stdout, cutoff_epoch, folder)


def pull_batch_tar(serial: str | None, phone_root: str, folder: str, batch: list[tuple[str, int, int]], dest_dir: Path) -> int:
    expected = {path: (size, mtime) for path, size, mtime in batch}
    if len(expected) != len(batch):
        raise ValueError("Duplicate paths in archive manifest")
    quoted = " ".join(shlex.quote("./" + safe_relative_path(path)) for path in expected)
    remote_dir = f"{phone_root}/{folder}"
    remote_cmd = f"cd {shlex.quote(remote_dir)} && tar -cf - {quoted}"
    with tempfile.TemporaryFile() as stderr:
        with subprocess.Popen(adb_cmd(serial, "exec-out", remote_cmd), stdout=subprocess.PIPE, stderr=stderr) as proc:
            assert proc.stdout is not None
            try:
                extracted = copy_staged_archive(proc.stdout, expected, dest_dir)
                while proc.stdout.read(64 * 1024):
                    pass
            except BaseException:
                proc.kill()
                raise
            if proc.wait() != 0:
                raise RuntimeError(f"ADB archive creation failed for {folder} (exit {proc.returncode})")
    return extracted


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
        "--checksum",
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
    parser.add_argument("--delete-after", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.delete_after:
        parser.error("--delete-after is disabled: desktop backups never delete phone originals")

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
    custom_scope = args.remote != DEFAULT_RCLONE_REMOTE or bool(args.serial or args.phone_root)
    cutoff_epoch = parse_timestamp(args.since) if args.since else (0 if custom_scope else int(state["last_cutoff_epoch"]))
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

    try:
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

            stage_dir.mkdir(parents=True, exist_ok=True)
            dest_dir = Path(tempfile.mkdtemp(prefix=f"{folder}-", dir=stage_dir.resolve()))

            pulled = 0
            for i in range(0, len(new_files), TAR_BATCH_SIZE):
                batch = new_files[i : i + TAR_BATCH_SIZE]
                pulled += pull_batch_tar(args.serial, phone_root, folder, batch, dest_dir)
            if pulled != len(new_files):
                raise ValueError(f"{folder}: expected {len(new_files)} files, staged {pulled}")
            log(f"{folder}: pulled {pulled}/{len(new_files)} files to {dest_dir}", log_file)
            rc = upload_folder_rclone(rclone_exe, dest_dir, args.remote, folder, dry_run=False, log_file=log_file)
            if rc != 0:
                raise RuntimeError(f"rclone copy failed for {folder} (exit {rc}); staging kept")
            total_uploaded += pulled
            if not args.keep_stage:
                shutil.rmtree(dest_dir)
            log(f"{folder}: uploaded {pulled} files.", log_file)
    except (OSError, RuntimeError, ValueError, tarfile.TarError) as exc:
        log(f"ERROR: {exc}; watermark unchanged.", log_file)
        sys.exit(1)

    if not args.dry_run and not args.images_only and not args.since and not custom_scope:
        state["last_cutoff_epoch"] = run_start_epoch
        state["last_cutoff_iso"] = epoch_to_local_iso(run_start_epoch)
        state["last_run_iso"] = epoch_to_local_iso(int(time.time()))
        state["last_uploaded_count"] = total_uploaded
        save_state(state)
        log(f"Watermark advanced to: {state['last_cutoff_iso']}", log_file)

    elapsed = time.monotonic() - t0
    log(
        f"=== Backup Complete in {elapsed:.1f}s (uploaded={total_uploaded}, dry_run={args.dry_run}) ===",
        log_file,
    )


if __name__ == "__main__":
    main()
