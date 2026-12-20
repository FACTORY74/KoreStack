import json
import os
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

KORESTACK_ROOT = str(Path(os.environ["KORESTACK_ROOT"]))
if KORESTACK_ROOT not in sys.path:
    sys.path.insert(0, KORESTACK_ROOT)

from KoreStack.backup_restore import (
    BACKUP_PREFIX,
    _validate_data_roots,
    _validate_external_backup_dir,
    backup_datacontrol,
    restore_datacontrol,
)


class BackupRestoreTests(unittest.TestCase):
    def test_restore_rejects_mismatched_byte_count(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive_path = root / "invalid.zip"
            target = root / "restored"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("manifest.json", json.dumps({"scope": "datacontrol", "file_count": 1, "total_bytes": 10}))
                archive.writestr("datacontrol/state.txt", "short")

            with self.assertRaisesRegex(ValueError, "byte count"):
                restore_datacontrol(archive_path, target)
            self.assertFalse(target.exists())

    def test_restore_rejects_duplicate_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive_path = root / "invalid.zip"
            target = root / "restored"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("manifest.json", json.dumps({"scope": "datacontrol", "file_count": 2}))
                archive.writestr("datacontrol/state.txt", "first")
                archive.writestr("datacontrol/./state.txt", "second")

            with self.assertRaisesRegex(ValueError, "duplicate path"):
                restore_datacontrol(archive_path, target)
            self.assertFalse(target.exists())

    def test_backup_restores_datacontrol_and_excludes_sibling_datauser(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "suite" / "datacontrol"
            user_data = root / "suite" / "datauser"
            backup_dir = root / "external-backups"
            target = root / "restored" / "datacontrol"
            source.mkdir(parents=True)
            user_data.mkdir()
            (source / "service" / "state.db").parent.mkdir()
            (source / "service" / "state.db").write_bytes(b"database state")
            (user_data / "private.txt").write_text("not in scope", encoding="utf-8")

            archive = backup_datacontrol(source, backup_dir)

            with zipfile.ZipFile(archive) as snapshot:
                self.assertIn("datacontrol/service/state.db", snapshot.namelist())
                self.assertNotIn("datauser/private.txt", snapshot.namelist())

            restored = restore_datacontrol(archive, target)

            self.assertEqual(restored, target)
            self.assertEqual((target / "service" / "state.db").read_bytes(), b"database state")
            self.assertFalse((target / "datauser" / "private.txt").exists())

    def test_backup_prunes_only_old_suite_archives(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "datacontrol"
            backup_dir = root / "backups"
            source.mkdir()
            backup_dir.mkdir()
            old_archive = backup_dir / f"{BACKUP_PREFIX}old.zip"
            unrelated = backup_dir / "unrelated.zip"
            old_archive.write_bytes(b"old")
            unrelated.write_bytes(b"keep")
            now = datetime.now(timezone.utc)
            old_time = (now - timedelta(days=31)).timestamp()
            os.utime(old_archive, (old_time, old_time))
            os.utime(unrelated, (old_time, old_time))

            created = backup_datacontrol(source, backup_dir, now=now)

            self.assertTrue(created.is_file())
            self.assertFalse(old_archive.exists())
            self.assertTrue(unrelated.exists())

    def test_backup_rejects_output_inside_source_and_external_config_in_repo(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "suite" / "datacontrol"
            source.mkdir(parents=True)

            with self.assertRaisesRegex(ValueError, "inside datacontrol"):
                backup_datacontrol(source, source / "backups")
            with self.assertRaisesRegex(ValueError, "separate from protected path"):
                _validate_external_backup_dir(root / "suite" / "backups", (root / "suite",))
            with self.assertRaisesRegex(ValueError, "must be separate directories"):
                _validate_data_roots(source, source / "user-data")

    def test_restore_rejects_archive_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive_path = root / "malicious.zip"
            target = root / "restore" / "datacontrol"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr(
                    "manifest.json",
                    json.dumps({"scope": "datacontrol", "file_count": 1}),
                )
                archive.writestr("datacontrol/../../outside.txt", "unsafe")

            with self.assertRaisesRegex(ValueError, "Invalid backup archive path"):
                restore_datacontrol(archive_path, target)
            self.assertFalse((root / "outside.txt").exists())
            self.assertFalse(target.exists())

    def test_restore_never_overwrites_an_existing_target(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "datacontrol"
            source.mkdir()
            (source / "state.json").write_text("{}", encoding="utf-8")
            archive = backup_datacontrol(source, root / "backups")
            target = root / "existing-datacontrol"
            target.mkdir()
            marker = target / "keep.txt"
            marker.write_text("preserve", encoding="utf-8")

            with self.assertRaises(FileExistsError):
                restore_datacontrol(archive, target)

            self.assertEqual(marker.read_text(encoding="utf-8"), "preserve")


if __name__ == "__main__":
    unittest.main()
