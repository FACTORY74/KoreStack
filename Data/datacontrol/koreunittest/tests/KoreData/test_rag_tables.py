"""Coverage for web-managed RAG tables, filtering and navigation."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient


ROOT = Path(os.environ["KORESTACK_ROOT"])
for path in (ROOT / "KoreData" / "KoreRAG", ROOT / "KoreData", ROOT / "KoreData" / "CommonCode"):
    sys.path.insert(0, str(path))

from app import database, endpoint_ui, navigation, registry, tables


class RAGTableTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.data_root = Path(self.temp.name)
        self.patches = [
            patch.object(registry, "_DBS_DIR", self.data_root / "databases"),
            patch.dict(endpoint_ui.cfg, {"data_dir": str(self.data_root)}),
            patch.object(navigation, "_provider_roots", return_value=[self.data_root / "databases"]),
        ]
        for patcher in self.patches:
            patcher.start()
        registry.reload()
        app = FastAPI()
        endpoint_ui.register_rag_ui(
            app, launch_ingestor=lambda name: None, ingest_procs={},
            stop_ingestor=lambda name: None, write_sync_status=lambda *args: None,
            assign_to_job=lambda proc: None,
        )
        self.client = TestClient(app)
        response = self.client.post("/ui/rag/databases", data={"name": "example", "display_name": "Example"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/ui/rag/databases/example/tables")

    def tearDown(self):
        self.client.close()
        for db_id in registry.list_database_ids():
            database.close_db_connection(db_id)
        for patcher in reversed(self.patches):
            patcher.stop()
        registry.reload()
        self.temp.cleanup()

    def make_records(self):
        tables.create_table("example", "records")
        tables.add_column("example", "records", "category", "TEXT")
        tables.add_column("example", "records", "amount", "INTEGER")

    def test_web_create_edit_filter_and_navigation_persist(self):
        base = "/ui/rag/databases/example/tables"
        self.assertEqual(self.client.post(base, data={"name": "records"}).status_code, 200)
        for name, kind in (("category", "TEXT"), ("amount", "INTEGER")):
            self.assertEqual(self.client.post(base + "/column", data={
                "table": "records", "name": name, "column_type": kind,
            }).status_code, 200)
        for category, amount in (("A & B", "7"), ("Other", "10")):
            self.assertEqual(self.client.post(base + "/row", data={
                "table": "records", "value.category": category, "value.amount": amount,
            }).status_code, 200)
        self.assertEqual(self.client.post(base + "/configure", data={
            "table": "records", "filter_columns": ["category", "amount"], "navigation_column": "category",
        }).status_code, 200)
        self.assertEqual(self.client.post(base + "/row", data={
            "table": "records", "key": "1", "value.category": "A & B", "value.amount": "8",
        }).status_code, 200)
        database.close_db_connection("example")
        registry.reload()
        result = tables.browse_table("example", "records", {"category": "A & B", "amount": "8"})
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["rows"][0]["amount"], 8)
        self.assertEqual(result["navigation_column"], "category")
        page = self.client.get(base, params={"table": "records", "filter.category": "A & B"})
        self.assertEqual(page.status_code, 200)
        self.assertIn("NAVIGATE / category", page.text)
        self.assertIn("A%20%26%20B", page.text)
        self.assertNotIn("<td>Other</td>", page.text)
        self.assertEqual(self.client.get("/ui/rag/explore/example").status_code, 200)
        self.assertEqual(self.client.get("/ui/rag/explore/example/json").json()["tables"][1]["navigation_column"], "category")
        self.assertEqual(endpoint_ui._database_info("example")["navigation"], {"type": "tables"})
        self.assertIn("TABLES", self.client.get("/ui/rag/databases").text)
        database.add_chunk("First chunk", db="example")
        database.add_chunk("Second chunk", db="example")
        chunks_page = self.client.get("/ui/rag", params={"db": "example", "view": "chunks", "limit": "1"})
        self.assertIn(">EXPLORE</a>", chunks_page.text)
        self.assertIn("view=chunks&limit=1&offset=1", chunks_page.text)
        next_page = self.client.get("/ui/rag", params={"db": "example", "view": "chunks", "limit": "1", "offset": "1"})
        self.assertIn("RAG CHUNKS", next_page.text)

    def test_invalid_inputs_are_visible_and_do_not_mutate_tables(self):
        self.make_records()
        base = "/ui/rag/databases/example/tables"
        response = self.client.post(base + "/row", data={
            "table": "records", "value.amount": "not a number",
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("amount must contain a valid integer", response.text)
        self.assertEqual(tables.browse_table("example", "records", {})["total"], 0)
        response = self.client.post(base + "/row", data={"table": "records", "value.amount": str(2**63)})
        self.assertEqual(response.status_code, 400)
        for path, data in (
            ("", {"name": "records; DROP TABLE chunks"}),
            ("/column", {"table": "records", "name": "bad", "column_type": "TEXT); DROP TABLE chunks;--"}),
            ("/configure", {"table": "records", "filter_columns": ["missing"]}),
            ("/row", {"table": "records", "key": "999", "value.amount": "1"}),
        ):
            self.assertEqual(self.client.post(base + path, data=data).status_code, 400)
        self.assertEqual(self.client.get(base, params={"table": "records", "filter.missing": "x"}).status_code, 400)
        self.assertEqual(self.client.get(base, params={"table": "records", "offset": "-1"}).status_code, 400)
        self.assertEqual(database.get_status("example")["total_chunks"], 0)

    def test_chunks_and_virtual_tables_are_protected_and_index_stays_in_sync(self):
        chunk = database.add_chunk("original searchable text", title="Record", db="example")
        with database.db_connection("example") as conn:
            conn.execute("CREATE VIRTUAL TABLE search_index USING fts5(body)")
        self.assertEqual([item["name"] for item in tables.list_tables("example")], ["chunks"])
        for table in ("chunks_fts", "search_index", "search_index_data", "sqlite_sequence", "_korerag_table_views"):
            with self.assertRaises(ValueError):
                tables.browse_table("example", table, {})
        with self.assertRaises(ValueError):
            tables.save_row("example", "chunks", {"title": "Incorrect"}, str(chunk["id"]))
        with self.assertRaises(ValueError):
            tables.add_column("example", "chunks", "category", "TEXT")
        page = self.client.get("/ui/rag/databases/example/tables", params={"table": "chunks"})
        self.assertIn("EDIT CHUNK", page.text)
        database.update_chunk(chunk["id"], {"content": "replacement searchable text"}, db="example")
        self.assertEqual(len(database.search_chunks("replacement", db="example")), 1)
        self.assertEqual(len(database.search_chunks("original", db="example")), 0)

    def test_pagination_counts_and_existing_schema(self):
        self.make_records()
        tables.configure_table("example", "records", ["category"], "category")
        with database.db_connection("example") as conn:
            conn.executemany("INSERT INTO records(category, amount) VALUES (?, ?)", [("same", n) for n in range(105)])
            conn.execute('CREATE TABLE "existing table" ("code" TEXT PRIMARY KEY, "label" TEXT)')
            conn.execute('INSERT INTO "existing table" VALUES (?, ?)', ("key", "old"))
            conn.execute("CREATE TABLE no_key (label TEXT)")
        first = tables.browse_table("example", "records", {"category": "same"})
        second = tables.browse_table("example", "records", {"category": "same"}, offset=100)
        self.assertEqual(first["total"], 105)
        self.assertEqual(len(first["rows"]), 100)
        self.assertEqual(len(second["rows"]), 5)
        self.assertEqual(first["choices"]["category"], [{"value": "same", "total": 105}])
        page = self.client.get("/ui/rag/databases/example/tables", params={"table": "records", "filter.category": "same"})
        self.assertIn("offset=100", page.text)
        self.assertIn("filter.category=same", page.text)
        tables.save_row("example", "existing table", {"label": "new"}, "key")
        self.assertEqual(tables.browse_table("example", "existing table", {})["rows"][0]["label"], "new")
        self.assertFalse(tables.browse_table("example", "no_key", {})["editable"])
        with database.db_connection("example") as conn:
            conn.executemany("INSERT INTO records(category, amount) VALUES (?, ?)", [(f"group{n:03}", n) for n in range(205)])
        self.assertEqual(len(tables.browse_table("example", "records", {})["choices"]["category"]), 200)
        self.assertEqual(tables.browse_table("example", "records", {"category": "group204"})["total"], 1)
        tables.add_column("example", "records", "price", "REAL")
        with self.assertRaises(ValueError):
            tables.save_row("example", "records", {"price": "nan"})

    def test_schema_change_allows_browsing_configuration_to_be_repaired(self):
        self.make_records()
        tables.configure_table("example", "records", ["category"], "category")
        with database.db_connection("example") as conn:
            conn.execute("ALTER TABLE records RENAME COLUMN category TO renamed")
        page = self.client.get("/ui/rag/databases/example/tables", params={"table": "records"})
        self.assertEqual(page.status_code, 200)
        self.assertIn("The table schema changed", page.text)
        tables.configure_table("example", "records", ["renamed"], "renamed")
        self.assertIsNone(tables.browse_table("example", "records", {})["config_warning"])

    def test_removing_column_preserves_rows_and_updates_browsing_settings(self):
        self.make_records()
        tables.save_row("example", "records", {"category": "Books", "amount": "5"})
        tables.configure_table("example", "records", ["category", "amount"], "category")
        response = self.client.post("/ui/rag/databases/example/tables/column/delete", data={
            "table": "records", "name": "category",
        })
        self.assertEqual(response.status_code, 200)
        database.close_db_connection("example")
        result = tables.browse_table("example", "records", {"amount": "5"})
        self.assertEqual(result["rows"], [{"id": 1, "amount": 5}])
        self.assertEqual(result["filter_columns"], ["amount"])
        self.assertIsNone(result["navigation_column"])
        self.assertIsNone(result["config_warning"])
        self.assertFalse(tables.has_table_navigation("example"))

    def test_column_removal_rejects_protected_and_dependent_columns(self):
        self.make_records()
        tables.configure_table("example", "records", ["category"], "category")
        with database.db_connection("example") as conn:
            conn.execute("CREATE INDEX category_index ON records(category)")
            conn.execute("CREATE TABLE single_column (label TEXT)")
        for table, column in (
            ("records", "id"), ("records", "category"), ("records", "missing"),
            ("chunks", "title"), ("chunks_fts", "title"), ("single_column", "label"),
            ("records", 'amount"; DROP TABLE records; --'),
        ):
            response = self.client.post("/ui/rag/databases/example/tables/column/delete", data={
                "table": table, "name": column,
            })
            self.assertEqual(response.status_code, 400, response.text)
        result = tables.browse_table("example", "records", {})
        self.assertEqual([column["name"] for column in result["columns"]], ["id", "category", "amount"])
        self.assertEqual(result["navigation_column"], "category")
        self.assertEqual(result["filter_columns"], ["category"])
        self.assertEqual(self.client.post("/ui/rag/databases/unknown/tables/column/delete", data={
            "table": "records", "name": "category",
        }).status_code, 404)

    def test_failed_settings_update_rolls_back_column_removal(self):
        self.make_records()
        tables.configure_table("example", "records", ["category"], "category")
        with database.db_connection("example") as conn:
            conn.execute(
                "CREATE TRIGGER prevent_view_update BEFORE UPDATE ON _korerag_table_views "
                "BEGIN SELECT RAISE(ABORT, 'settings update blocked'); END",
            )
        response = self.client.post("/ui/rag/databases/example/tables/column/delete", data={
            "table": "records", "name": "category",
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("settings update blocked", response.text)
        result = tables.browse_table("example", "records", {})
        self.assertIn("category", [column["name"] for column in result["columns"]])
        self.assertEqual(result["navigation_column"], "category")

    def test_custom_navigation_provider_is_not_replaced(self):
        self.make_records()
        tables.configure_table("example", "records", [], "category")
        with (
            patch.object(endpoint_ui, "provider_supports", return_value=True),
            patch.object(endpoint_ui, "_rag_navigation_explore_payload", return_value={"custom": True}),
        ):
            self.assertEqual(self.client.get("/ui/rag/explore/example/json").json(), {"custom": True})

    def test_database_creation_does_not_overwrite_processing_descriptor(self):
        folder = self.data_root / "databases" / "reserved"
        folder.mkdir()
        descriptor = folder / "reserved.json"
        descriptor.write_text(json.dumps({"managed_by": "ingestor"}), encoding="utf-8")
        response = self.client.post("/ui/rag/databases", data={"name": "reserved"})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(json.loads(descriptor.read_text())["managed_by"], "ingestor")
        self.assertFalse((folder / "reserved.db").exists())
        self.assertEqual(self.client.get("/ui/rag/databases/unknown/tables").status_code, 404)
        self.assertEqual(self.client.post("/ui/rag/databases/unknown/tables", data={"name": "records"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
