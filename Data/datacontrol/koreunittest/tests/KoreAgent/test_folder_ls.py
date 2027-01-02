# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Regression tests for explicit immediate-subfolder listing in the FileAccess Skill.
# ====================================================================================================

from __future__ import annotations

import sys
import tempfile
import unittest
import os
from pathlib import Path
from unittest.mock import patch


REPO_ROOT = Path(os.environ["KORESTACK_ROOT"])
APP_ROOT  = REPO_ROOT / "KoreAgent2" / "app"

if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from system_skills.FileAccess import file_access_skill


class FolderListTests(unittest.TestCase):
    def test_absolute_paths_ignore_conversation_directory(self):
        with tempfile.TemporaryDirectory() as tmp, patch("KoreFile.filesystem.get_datauser_root", return_value=Path(tmp).resolve()):
            root = Path(tmp)
            (root / "reports").mkdir()
            (root / "inbox").mkdir()
            with patch.object(file_access_skill, "get_file_cwd", return_value="reports"), \
                 patch.object(file_access_skill, "set_file_cwd") as change:
                self.assertEqual(file_access_skill.file_pwd(), "/reports")
                self.assertEqual(file_access_skill.folder_exists("/inbox"), "yes")
                self.assertEqual(file_access_skill.folder_exists("inbox"), "no")
                self.assertEqual(file_access_skill.file_write("x.txt", "report"), "Wrote /reports/x.txt")
                self.assertEqual(file_access_skill.file_write("/x.txt", "root"), "Wrote /x.txt")
                self.assertEqual(file_access_skill.file_read("/x.txt"), "root\n")
                self.assertEqual(file_access_skill.file_read("x.txt"), "report\n")
                self.assertIn("/inbox/", file_access_skill.file_ls("/"))
                self.assertEqual(file_access_skill.file_cd("/"), "Current directory: /")
                change.assert_called_once_with("")

    def test_folder_ls_lists_visible_immediate_folders_with_paging(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for name in ("Alpha", "bravo", "charlie", ".hidden"):
                (root / name).mkdir()
            (root / "not_a_folder.txt").write_text("file", encoding="utf-8")
            with patch("KoreFile.filesystem.get_datauser_root", return_value=root):
                all_folders = file_access_skill.folder_ls("/")
                first_page  = file_access_skill.folder_ls("/", include_hidden=False, limit=2)
                second_page = file_access_skill.folder_ls("/", include_hidden=False, offset=2, limit=2)

        self.assertIn("4 total; showing 1-4", all_folders)
        self.assertIn("/.hidden/", all_folders)
        self.assertIn("3 total; showing 1-2", first_page)
        self.assertIn("/Alpha/", first_page)
        self.assertIn("/bravo/", first_page)
        self.assertNotIn(".hidden", first_page)
        self.assertIn("offset=2", first_page)
        self.assertIn("3 total; showing 3-3", second_page)
        self.assertIn("/charlie/", second_page)


if __name__ == "__main__":
    unittest.main()
