import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import backup_whatsapp as app


class BackupSafetyTests(unittest.TestCase):
    def test_phone_scan_requires_completion(self):
        data = b"1700000000|5|./Album/photo.jpg\0"
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            app.parse_phone_listing(data, 0, "Images")
        self.assertEqual(app.parse_phone_listing(data + b"WA_SCAN_OK\0", 0, "Images"),
                         (1, [("Album/photo.jpg", 5, 1700000000)]))

    def test_archive_requires_every_expected_file(self):
        def media_tar():
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w") as archive:
                member = tarfile.TarInfo("./Album/photo.jpg")
                member.size = 5
                member.mtime = 1700000000
                archive.addfile(member, io.BytesIO(b"photo"))
            stream.seek(0)
            return stream

        expected = {"Album/photo.jpg": (5, 1700000000)}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(app.copy_staged_archive(media_tar(), expected, root), 1)
            self.assertEqual((root / "Album/photo.jpg").read_bytes(), b"photo")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "Incomplete archive"):
                app.copy_staged_archive(media_tar(), {**expected, "video.mp4": (1, 1700000000)}, Path(tmp))

    def test_desktop_delete_option_stops_before_connecting(self):
        with patch.object(sys, "argv", ["backup_whatsapp.py", "--delete-after"]), \
             patch.object(app, "check_adb_connected") as adb, contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as exit_ctx:
                app.main()
            self.assertEqual(exit_ctx.exception.code, 2)
            self.assertIn("desktop backups never delete phone originals", err.getvalue())
            adb.assert_not_called()

    def test_incomplete_copy_never_uploads_or_saves_watermark(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as ctx:
            root = Path(tmp)
            ctx.enter_context(patch.object(sys, "argv", ["backup_whatsapp.py"]))
            ctx.enter_context(patch.object(app, "LOG_DIR", root / "logs"))
            ctx.enter_context(patch.object(app, "STATE_FILE", root / "state.json"))
            ctx.enter_context(patch.object(app, "ALL_MEDIA_FOLDERS", ["Images"]))
            ctx.enter_context(patch.object(app, "find_rclone", return_value="rclone"))
            ctx.enter_context(patch.object(app, "check_adb_connected", return_value=True))
            if hasattr(app, "DEFAULT_STAGE_DIR"):
                ctx.enter_context(patch.object(app, "DEFAULT_STAGE_DIR", root / "stage"))
                ctx.enter_context(patch.object(app, "detect_phone_media_root", return_value="/fixture"))
            else:
                ctx.enter_context(patch.object(app, "STAGE_DIR", root / "stage"))
                ctx.enter_context(patch.object(app.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)))
            ctx.enter_context(patch.object(app, "list_new_phone_files",
                                           return_value=(1, [("photo.jpg", 5, 1700000000)])))
            ctx.enter_context(patch.object(app, "pull_batch_tar", side_effect=ValueError("Incomplete archive")))
            upload = ctx.enter_context(patch.object(app, "upload_folder_rclone"))
            state = ctx.enter_context(patch.object(app, "save_state"))
            ctx.enter_context(contextlib.redirect_stdout(io.StringIO()))
            with self.assertRaises(SystemExit) as exit_ctx:
                app.main()
            self.assertEqual(exit_ctx.exception.code, 1)
            upload.assert_not_called()
            state.assert_not_called()


if __name__ == "__main__":
    unittest.main()
