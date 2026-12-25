import os
import sqlite3
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreData"
for path in (ROOT / "KoreLibrary", ROOT / "CommonCode"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app import database as db
from app.server import app


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        isolated = patch.multiple(db, DATA_DIR=root, _DB_PATH=root / "library.db",
                                  _BUNDLED_CATALOGS_DIR=root / "bundled", _connections={})
        isolated.start()
        self.addCleanup(isolated.stop)
        self.addCleanup(lambda: [conn.close() for conn in db._connections.values()])
        db.init_db()
        self.client = TestClient(app)
        db.add_book("Sea", "Longships", catalog="sea")
        with db.reading_db("sea:1") as (conn, ref):
            conn.execute("""INSERT INTO locations(book,block,fraction,label,note,annotation)
                            VALUES (?,2,0.4,'Here','Note',1)""", (ref,))

    def perform(self, action, catalog="sea", **options):
        return self.client.post(f"/api/catalogs/{catalog}/maintenance",
                                json={"action": action, "confirm": catalog, **options})

    def notes(self):
        with db.reading_db() as (conn, _):
            return [tuple(r) for r in conn.execute("SELECT book,note FROM locations ORDER BY book")]

    def test_single_move_reader_failure_rolls_back_both_indexes(self):
        with db.reading_db() as (conn, _):
            conn.execute("""CREATE TRIGGER fail_move BEFORE UPDATE ON locations
                            BEGIN SELECT RAISE(ABORT,'reader failure'); END""")
        with self.assertRaises(ValueError):
            db.move_book("sea:1", "local")
        self.assertEqual(self.notes(), [("sea:1", "Note")])
        self.assertEqual(len(db.search_books("longships", catalog="sea")), 1)
        self.assertFalse(db.search_books("longships", catalog="local"))
        self.assertFalse(db.list_books(catalog="local"))

    def test_recycle_export_restore_purge(self):
        original = db.get_book("sea:1")
        self.assertTrue(db.delete_book("sea:1"))
        self.assertFalse(db.search_books("longships", catalog="sea"))
        self.assertIn("Restore book", self.client.get("/ui/library/maintenance?catalog=sea").text)
        with patch("tempfile.tempdir", str(db.DATA_DIR)):
            export = self.client.get("/api/catalogs/sea/export")
        export.raise_for_status()
        self.assertNotIn(b"recycle_bin", export.content)
        db.add_book("Another", "Book", catalog="sea")
        self.perform("restore", book=1).raise_for_status()
        self.assertEqual(db.get_book("sea:1"), original)
        self.assertEqual(self.notes(), [("sea:1", "Note")])
        self.assertTrue(db.search_books("longships", catalog="sea"))
        db.delete_book("sea:1")
        self.perform("purge", book=1).raise_for_status()
        self.assertFalse(self.notes())
        self.assertEqual(self.perform("restore", book=1).status_code, 404)

    def test_archive_and_restore_protect_existing_collections(self):
        db._BUNDLED_CATALOGS_DIR.mkdir()
        (db._BUNDLED_CATALOGS_DIR / "bundled.db").write_bytes(db.get_db_path("sea").read_bytes())
        for action in ("archive", "delete"):
            for key in ("local", "bundled"):
                self.assertEqual(self.perform(action, key).status_code, 400)
        backup = self.perform("backup").json()["snapshot"]
        self.assertEqual(self.client.post(f"/api/snapshots/{backup}/restore",
                                          json={"destination": "sea"}).status_code, 409)
        snapshot = self.perform("archive").json()["snapshot"]
        self.assertFalse(self.notes())
        self.assertNotIn("sea", db.list_writable_catalogs())
        self.assertIn("Restore collection", self.client.get("/ui/library/maintenance").text)
        self.client.post(f"/api/snapshots/{snapshot}/restore", json={"destination": "copy"}).raise_for_status()
        self.assertEqual(self.notes(), [("copy:1", "Note")])
        self.assertTrue(db.search_books("longships", catalog="copy"))
        self.perform("delete", "copy").raise_for_status()
        self.assertNotIn("copy", db.list_writable_catalogs())
        self.client.delete(f"/api/snapshots/{snapshot}").raise_for_status()
        self.assertEqual(self.client.delete(f"/api/snapshots/{snapshot}").status_code, 404)

    def test_rebuild_rollback_and_optimise(self):
        with patch.object(db, "_fts_insert", side_effect=sqlite3.OperationalError("disk full")):
            self.assertEqual(self.perform("rebuild").status_code, 500)
        self.assertTrue(db.search_books("longships", catalog="sea"))
        with db.db_connection("sea") as conn:
            conn.execute("DROP TABLE books_fts")
        self.perform("rebuild").raise_for_status()
        self.perform("optimise").raise_for_status()
        self.assertTrue(db.search_books("longships", catalog="sea"))
