"""Persistent tool dispatch against isolated local storage and fake delivery providers."""
import json
import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(os.environ["KORESTACK_ROOT"])
sys.path.insert(0, str(ROOT / "KoreAgent" / "app"))

from persistent_tasks import TaskStore, task_session_id  # noqa: E402
from skill_executor import execute_tool_call, skill_manager  # noqa: E402
from task_operations import delete_operations, operation_scope, read_operations, save_routed_collection  # noqa: E402
from working_data import (  # noqa: E402
    auto_route_working_data_result,
    get_prompt_working_data_collections,
    hydrate_working_data,
    working_data_get,
)


class TaskOperationsTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.output = self.root / "datauser"
        self.store = TaskStore(self.root, self.output, clock=lambda: 100)
        self.store.start()
        self.task = {"id": self.root.name, "run_number": 1, "note": ""}
        self.enterContext(patch("system_skills.WorkingData.collections.service.datasets_store"))
        self.addCleanup(hydrate_working_data, {}, task_session_id(self.task))
        self.enterContext(patch("KoreCommon.datauser_fs.get_datauser_root", return_value=self.output))
        self.enterContext(patch("sessions.tool_state.fetch_conversation_for_session", return_value=None))
        self.lookup = self.enterContext(patch.object(skill_manager, "get_tool", return_value=None))
        self.provider = self.enterContext(patch.object(skill_manager, "invoke"))

    def call(self, tool, **args):
        module = "working_data.py" if tool.startswith("working_data_") else "system_skills/FileAccess/file_access_skill.py"
        gates = {tool: (f"KoreAgent/app/{module}", tool)}
        return execute_tool_call(tool, args, {}, catalog_gates=gates)

    def restart(self):
        self.store = TaskStore(self.root, self.output, clock=lambda: 200)
        self.store.start()
        self.task.pop("operations", None)
        self.task.pop("outputs", None)

    def test_malformed_checkpoint_preserves_writes_and_retries_only_missing_file(self):
        def run():
            with operation_scope(self.store, self.task):
                for i in range(10):
                    result = self.call("file_write", path=f"datauser/stories/{i}.html", content=f"Article {i}")
                    self.assertFalse(result.is_error)
                self.assertEqual(len(self.task["outputs"]), 10)
                json.loads("{malformed checkpoint")

        with ThreadPoolExecutor(max_workers=1) as worker:
            with self.assertRaises(json.JSONDecodeError):
                worker.submit(run).result()
        with self.store.connect() as db:
            self.assertEqual(len(read_operations(db, self.task)), 10)
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE event='Operation'").fetchone()[0], 10)
        self.restart()
        (self.output / "stories" / "5.html").unlink()
        with operation_scope(self.store, self.task):
            self.assertEqual(len(self.task["outputs"]), 9)
            for i in range(10):
                result = self.call("file_write", path=f"datauser/stories/{i}.html", content=f"Article {i}")
                self.assertEqual(result.result.startswith("Verified existing"), i != 5)
            self.assertEqual(len(self.task["operations"]), 11)
            self.assertEqual((self.output / "stories" / "5.html").read_text(), "Article 5\n")
            self.assertEqual(len(self.task["outputs"]), 10)

    def test_interrupted_write_and_append_are_reconciled_against_actual_bytes(self):
        with operation_scope(self.store, self.task):
            with patch("task_operations._finish", side_effect=RuntimeError("simulated crash")):
                with self.assertRaises(RuntimeError):
                    self.call("file_write", path="datauser/report.txt", content="First")
        self.restart()
        with operation_scope(self.store, self.task):
            self.assertEqual(self.task["outputs"], ["report.txt"])
            self.call("file_append", path="datauser/report.txt", content="Second")
            self.call("file_append", path="datauser/report.txt", content="Second")
            self.assertEqual((self.output / "report.txt").read_text(), "First\nSecond\n")
            (self.output / "report.txt").write_text("Edited")
            self.assertTrue(self.call("file_append", path="datauser/report.txt", content="Second").is_error)
            self.assertEqual((self.output / "report.txt").read_text(), "Edited")

    def test_only_current_version_is_evidence_and_invalid_arguments_never_write(self):
        with operation_scope(self.store, self.task):
            for args in ({}, {"path": "datauser/test.txt"}, {"path": ["test.txt"], "content": "text"},
                         {"path": "../outside.txt", "content": "text"}):
                self.assertTrue(self.call("file_write", **args).is_error)
                self.assertEqual(self.task["operations"][-1]["status"], "failed")
            path = self.output / "test.txt"
            self.assertFalse(path.exists())
            self.call("file_write", path="datauser/test.txt", content="First")
            first = path.read_bytes()
            self.call("file_write", path="datauser/test.txt", content="New\ntext")
            self.assertEqual(path.read_bytes(), f"New{os.linesep}text{os.linesep}".encode())
            self.assertNotIn("path", self.task["operations"][-2])
            self.assertEqual(self.task["operations"][-1]["path"], "test.txt")
            path.write_bytes(first)
            with self.store.connect() as db:
                self.assertFalse(any("path" in op for op in read_operations(db, self.task)))

    def test_crash_after_delivery_submission_requires_review_on_restart(self):
        self.task["note"] = "approve: delivery_publish_html"
        self.provider.return_value = {"published": True, "message_id": "receipt"}
        with operation_scope(self.store, self.task):
            with patch("task_operations._finish", side_effect=RuntimeError("simulated crash")):
                with self.assertRaises(RuntimeError):
                    self.publish()
        self.restart()
        with operation_scope(self.store, self.task):
            self.assertEqual(self.task["operations"][-1]["status"], "uncertain")
            self.assertTrue(self.publish().is_error)
        self.provider.assert_called_once()

    def test_working_data_survives_restart_and_changed_source_invalidates_reuse(self):
        with operation_scope(self.store, self.task):
            self.call("working_data_save", name="draft", value="First")
            self.call("file_write_from_working_data", working_data_name="draft", path="datauser/report.txt")
            hydrate_working_data({})
        self.restart()
        with operation_scope(self.store, self.task):
            self.assertEqual(working_data_get("draft"), "First")
            self.call("working_data_save", name="draft", value="Updated")
            self.call("file_write_from_working_data", working_data_name="draft", path="datauser/report.txt")
            self.assertEqual((self.output / "report.txt").read_text(), "Updated")
        with self.store.connect(True) as db:
            delete_operations(db, self.task["id"])
            self.assertEqual(read_operations(db, self.task), [])
            self.assertIsNone(db.execute("SELECT 1 FROM task_working_data").fetchone())

    def test_auto_routed_records_survive_restart(self):
        self.lookup.return_value = {"transport": "http", "service": "fake"}
        self.provider.return_value = [{"id": i, "title": f"Article {i}"} for i in range(10)]
        with operation_scope(self.store, self.task):
            records = self.call("feed_search").result
            self.assertTrue(auto_route_working_data_result("feed_search", {}, records))
            save_routed_collection()
            hydrate_working_data({})
        self.restart()
        with operation_scope(self.store, self.task):
            self.assertEqual(self.task["operations"][0]["summary"], "10 records")
            name = get_prompt_working_data_collections()[0]["name"]
            self.assertIn("Article 0", working_data_get(name))

    def publish(self, text="briefing"):
        self.lookup.return_value = {"transport": "http", "service": "fake"}
        return self.call("delivery_publish_html", chat_name="test", html_body=text)

    def test_delivery_requires_approval_and_reuses_receipt_even_after_reopen(self):
        self.task["note"] = "Do not approve: delivery_publish_html"
        with operation_scope(self.store, self.task):
            self.assertTrue(self.publish().is_error)
        self.provider.assert_not_called()
        self.task["note"] = "approve: delivery_publish_html"
        self.provider.return_value = {"published": True, "message_id": "receipt-1"}
        with operation_scope(self.store, self.task):
            self.assertFalse(self.publish().is_error)
        self.restart()
        self.task["run_number"] += 1
        with operation_scope(self.store, self.task):
            self.assertEqual(self.publish().result["message_id"], "receipt-1")
            self.assertTrue(self.publish("changed").is_error)
        self.provider.assert_called_once()
        self.publish()
        self.assertEqual(self.provider.call_count, 2, "ordinary chat should bypass task policy")

    def test_provider_timeout_or_missing_receipt_never_replays(self):
        def timeout(*_):
            with self.store.connect() as db:
                self.assertEqual(read_operations(db, self.task)[-1]["status"], "pending")
            raise TimeoutError("disconnected")

        self.task["note"] = "approve: delivery_publish_html"
        self.provider.side_effect = timeout
        with operation_scope(self.store, self.task):
            with self.assertRaises(TimeoutError):
                self.publish()
            self.assertEqual(self.task["operations"][-1]["status"], "uncertain")
        self.restart()
        with operation_scope(self.store, self.task):
            self.assertTrue(self.publish("different").is_error)
        self.provider.assert_called_once()
        self.task["id"] += "_other"
        self.provider.side_effect = None
        self.provider.return_value = {"published": True}
        with operation_scope(self.store, self.task):
            self.assertTrue(self.publish().is_error)
            self.assertEqual(self.task["operations"][-1]["status"], "uncertain")
            self.assertTrue(self.publish().is_error)
        self.assertEqual(self.provider.call_count, 2)
