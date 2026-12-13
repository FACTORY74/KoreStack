"""Cross-service scheduling, worker, indexing and test discovery contracts."""
import asyncio
import ast
import sqlite3
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from fastapi import FastAPI

from KoreCode.app.workspace_artifacts import rebuild_workspace_artifacts
from KoreCommon.skill_service import SkillInvocation, register_skill_invocation_routes
from KoreCommon.test_results import result_page
from KoreCron import main as cron
from KoreStack.main import SUITE_ROOT, changed_service_slugs
from KoreUnitTest import service


class HousekeepingTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_sync_skills_are_offloaded_and_async_skills_are_awaited(self):
        async def probe():
            async def who():
                return threading.get_ident()

            app = FastAPI()
            register_skill_invocation_routes(app, {"sync": threading.get_ident, "async": who})
            invoke = app.routes[-1].endpoint
            sync_result  = await invoke("sync", SkillInvocation())
            async_result = await invoke("async", SkillInvocation())
            self.assertNotEqual(sync_result["result"], threading.get_ident())
            self.assertEqual(async_result["result"], threading.get_ident())

        asyncio.run(probe())

    def test_deletions_and_shared_module_edits(self):
        a, b = self.root / "one", self.root / "two"
        roots = {a: "one", b: "two"}
        self.assertEqual(changed_service_slugs({a / "x.py": 1}, {}, roots), {"one"})
        shared = SUITE_ROOT / "KoreCommon" / "config.py"
        self.assertEqual(changed_service_slugs({shared: 1}, {shared: 2}, roots), {"one", "two"})

    def test_changed_test_is_pending_in_queue_grid_and_summary(self):
        source = self.root / "test_sample.py"
        source.write_text("pass")
        case = {"path": source, "area": "sample", "id": "sample"}
        with (
            patch.object(service, "cases", return_value=[case]),
            patch.object(service, "_execute", return_value=("passed", {"tests_run": 1})),
            patch.object(service, "DATA_ROOT", self.root),
            patch.object(service, "RUNS_DIR", self.root / "runs"),
            patch.object(service, "DB_PATH", self.root / "test.db"),
        ):
            service._run_case(case, service.build_id())
            self.assertEqual(service._pending(service.build_id()), [])
            source.write_text("assert False")
            self.assertEqual(service._pending(service.build_id()), [case])
            self.assertEqual(service.grid()["tests"][0]["results"], {})
            self.assertEqual(service.summary()["pending"], 1)
            self.assertEqual(service.run_detail("sample")["status"], "pending")

    def test_empty_network_is_not_successful(self):
        with patch.object(cron, "_http", return_value={"run": {"nodes": {}}}), \
                patch.object(cron, "_service_url", return_value="http://example.test"):
            with self.assertRaisesRegex(RuntimeError, "no valid block"):
                cron._fire({"target": "network", "network_id": "empty"})

    def test_declined_trigger_does_not_consume_scheduled_slot(self):
        trigger = {"id": "example", "schedule": {"type": "interval", "minutes": 5}}
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        with (
            patch.object(cron, "STOP", stop),
            patch.object(cron, "_read", return_value={}),
            patch.object(cron, "_triggers", return_value=[trigger]),
            patch.object(cron, "_write") as save,
            patch.object(cron, "_dispatch", return_value=False) as dispatch,
        ):
            cron._scheduler()
        dispatch.assert_called_once_with(trigger)
        save.assert_not_called()

    def test_rebuild_parses_each_eligible_source_once(self):
        for folder in (".venv", "node_modules", "src"):
            subdir = self.root / folder
            subdir.mkdir()
            (subdir / "work.py").write_text("def work(a: str): return a", encoding="utf-8-sig")
        (self.root / "too_big.py").write_bytes(b" " * 1_500_001)
        with patch.object(ast, "parse", wraps=ast.parse) as parse:
            result = rebuild_workspace_artifacts(self.root)
        self.assertEqual(parse.call_count, 1)
        self.assertEqual(result["index"]["file_count"], 1)
        self.assertEqual(result["index"]["symbol_count"], 1)
        self.assertEqual(result["files"][0]["path"], "src/work.py")
        self.assertIn("work(a: str)", result["files"][0]["signatures"][0]["signature"])

    def test_suite_tests_take_precedence_and_local_additions_survive(self):
        suite = self.root / "Data" / "datacontrol" / "koreunittest" / "tests"
        local = self.root / "local"
        for folder in (suite, local):
            folder.mkdir(parents=True)
            (folder / "test_same.py").touch()
        (local / "test_extra.py").touch()
        with patch.object(service, "ROOT", self.root), patch.object(service, "TESTS_DIR", local):
            selected = {case["id"]: case["path"] for case in service.cases()}
        self.assertEqual(selected, {"test_same": suite / "test_same.py", "test_extra": local / "test_extra.py"})

    def test_result_pages_have_no_gaps_or_overlaps(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE results(build_id, test_id, started_at, finished_at, status)")
        db.executemany("INSERT INTO results VALUES (?, 'test', ?, 0, 'passed')", [(str(i), i) for i in range(22)])
        pages = [result_page(db, "21", page) for page in range(3)]
        self.assertEqual([p[1] for p in pages], [True, True, False])
        self.assertEqual([n for builds, _, _ in pages for n in builds], [str(i) for i in reversed(range(22))])
        self.assertEqual([len(p[2]) for p in pages], [10, 10, 2])
