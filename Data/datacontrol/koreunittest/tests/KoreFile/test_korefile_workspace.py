import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from KoreFile import DataUserConflictError, DataUserPathError, Workspace


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.files = self.enterContext(Workspace.temporary())

    def test_independent_directories_and_absolute_names(self):
        files = self.files
        other = Workspace(files.root)
        files.mkdir("/work")
        files.chdir("/work")
        self.assertEqual(files.write_text("draft.txt", "one"), "/work/draft.txt")
        files.append_text("draft.txt", " two")
        self.assertEqual(other.read_text("/work/draft.txt"), "one two")
        self.assertFalse(other.exists("draft.txt"))
        self.assertEqual(files.absolute("/data/real"), "/data/real")
        self.assertEqual(files.absolute("datauser/work"), "/work")
        self.assertEqual(files.chdir(".."), "/")

    def test_listing_and_copy(self):
        files = self.files
        files.write_json("a/file.json", {"ok": True})
        files.write_bytes("other", b"data")
        self.assertEqual(files.list(limit=1), (["/a/"], 2))
        self.assertEqual(files.list(offset=1), (["/other"], 2))
        self.assertEqual(files.find("*.json"), ["/a/file.json"])
        self.assertEqual(len(files.stat("other", digest=True)["sha256"]), 64)
        files.copy("a", "b")
        files.rename("b", "c")
        files.move("c/file.json", "file.json")
        files.delete("a", recursive=True)
        self.assertEqual(files.read_json("/file.json"), {"ok": True})

    def test_containment(self):
        for path in ("../escape", "/a/../../escape", "//server/share", "C:/test", self.files.root.parent):
            with self.subTest(path=path), self.assertRaises(DataUserPathError):
                self.files.resolve(path)
        with self.assertRaises(DataUserPathError):
            self.files.delete("/", recursive=True)

    def test_links_are_excluded_from_scans(self):
        outside = self.files.root.parent / "outside"
        outside.mkdir()
        link = self.files.root / "link"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            if sys.platform != "win32":
                self.skipTest("Directory symlinks unavailable")
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        self.assertEqual(self.files.list(), ([], 0))
        with self.assertRaises(DataUserPathError):
            self.files.write_text("link/file", "outside")

    def test_replace_failure_leaves_original_and_no_temporary_file(self):
        self.files.write_text("draft", "original")
        with patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
            self.files.write_text("draft", "replacement")
        self.assertEqual(self.files.read_text("draft"), "original")
        self.assertEqual(self.files.list(), (["/draft"], 1))
        with self.assertRaises(DataUserConflictError):
            self.files.write_text("draft", "replacement", overwrite=False)

    def test_only_one_process_can_replace_a_revision(self):
        files = self.files
        files.write_text("draft", "original")
        revision = files.stat("draft")["etag"]
        code = """
import sys
from pathlib import Path
from KoreFile import DataUserConflictError, Workspace
try:
    Workspace(Path(sys.argv[1])).write_text('draft', 'new', expected_etag=sys.argv[2])
except DataUserConflictError:
    sys.exit(10)
"""
        args = [sys.executable, "-c", code, str(files.root), revision]
        with subprocess.Popen(args) as first, subprocess.Popen(args) as second:
            self.assertEqual(sorted([first.wait(15), second.wait(15)]), [0, 10])
        files.delete("draft")
        with self.assertRaises(DataUserConflictError):
            files.write_text("draft", "stale", expected_etag=revision)
