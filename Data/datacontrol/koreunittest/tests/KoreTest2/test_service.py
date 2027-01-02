from __future__ import annotations

import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from KoreTest2 import service


class KoreTest2ServiceTests(unittest.TestCase):
    def test_prompt_stream_and_cleanup_use_agent2(self):
        urls = {"koreagent": "http://old/", "koreagent2": "http://new:39022/"}
        replies = [
            io.BytesIO(b'{"run_id":"abc"}'),
            io.BytesIO(b'data: {"type":"response","response":"hello"}\ndata: {"type":"done"}\n'),
            io.BytesIO(b'{"ok":true}'),
        ]
        with patch.object(service, "get_suite_urls_map", return_value=urls), patch.object(
            service.urllib.request, "urlopen", side_effect=replies
        ) as http:
            self.assertEqual(service._invoke(["Hi"], 10, [])["response"], "hello")
        post, stream, delete = [call.args[0] for call in http.call_args_list]
        self.assertTrue(post.full_url.startswith("http://new:39022/api/sessions/koretest2_"))
        self.assertEqual(json.loads(post.data), {"prompt": "Hi", "agent_version": 2})
        self.assertEqual(stream.full_url, "http://new:39022/api/runs/abc/stream")
        self.assertEqual(delete.get_method(), "DELETE")
        self.assertEqual(delete.full_url + "/prompt", post.full_url)

    def test_disabled_agent2_does_not_start_or_fall_back(self):
        with patch.object(service, "get_suite_urls_map", return_value={"koreagent": "http://old/"}):
            with self.assertRaisesRegex(RuntimeError, "KoreAgent2"):
                service.start_session()
            self.assertFalse(service._ACTIVE)

    def test_discovers_one_case_per_file(self) -> None:
        with TemporaryDirectory() as temp_dir:
            cases_dir = Path(temp_dir)
            (cases_dir / "KoreData_FeedTest_001.json").write_text(
                '{"prompt": "Find feed items.", "evaluation": {"type": "python", "assert": "not_empty"}}',
                encoding="utf-8",
            )
            with patch.object(service, "CASES_DIR", cases_dir):
                found = service.cases()
        self.assertEqual(found[0]["id"], "KoreData_FeedTest_001")
        self.assertEqual(found[0]["prompt"], "Find feed items.")

    def test_result_is_keyed_by_test_and_build(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            case = {"id": "KoreData_FeedTest_001", "prompt": "hello", "spec": {"evaluation": {"type": "python", "assert": "not_empty"}}}
            with patch.object(service, "DATA_ROOT", root), patch.object(service, "RUNS_DIR", root / "runs"), patch.object(service, "DB_PATH", root / "results.sqlite3"), patch.object(service, "_invoke", return_value={"response": "ok", "run_id": "run"}):
                service._run_case(case, "Build 1", service.time.monotonic() + 60)
                service._run_case(case, "Build 1", service.time.monotonic() + 60)
                conn = service._db()
                count = conn.execute("SELECT COUNT(*) FROM results WHERE test_id=? AND build_id=?", (case["id"], "Build 1")).fetchone()[0]
                conn.close()
        self.assertEqual(count, 1)

    def test_grid_keeps_build_history(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            cases_dir = root / "cases"
            cases_dir.mkdir()
            (cases_dir / "KoreData_FeedTest_001.json").write_text(
                '{"prompt": "prompt", "evaluation": {"type": "python", "assert": "not_empty"}}',
                encoding="utf-8",
            )
            with (
                patch.object(service, "DATA_ROOT", root),
                patch.object(service, "CASES_DIR", cases_dir),
                patch.object(service, "RUNS_DIR", root / "runs"),
                patch.object(service, "DB_PATH", root / "results.sqlite3"),
                patch.object(service, "build_id", return_value="Build 2"),
                patch.object(service, "_invoke", return_value={"response": "ok", "run_id": "run"}),
            ):
                case = service.cases()[0]
                service._run_case(case, "Build 1", service.time.monotonic() + 60)
                service._run_case(case, "Build 2", service.time.monotonic() + 60)
                result = service.grid()
                case["path"].write_text('{"prompt":"changed"}', encoding="utf-8")
                self.assertEqual(service.summary()["pending"], 1)
                self.assertNotIn("Build 2", service.grid()["tests"][0]["results"])
                self.assertEqual(service.run_detail(case["id"])["status"], "pending")
                self.assertEqual(service.run_detail(case["id"], "Build 1")["status"], "passed")
        self.assertEqual(result["builds"], ["Build 2", "Build 1"])
        self.assertEqual(result["tests"][0]["results"]["Build 1"]["status"], "passed")

    def test_builtin_assertions_match_legacy_cases(self) -> None:
        self.assertTrue(service._evaluate_assert("all_contains|first||second", "The first and second result"))
        self.assertTrue(service._evaluate_assert("none_contains|error||failed", "The result passed"))
        self.assertTrue(service._evaluate_assert("not_regex|error", "The result passed"))
        self.assertFalse(service._evaluate_assert("not_contains|error", "An error occurred"))

    def test_case_hash_changes_when_prompt_changes(self) -> None:
        case = {"id": "x", "prompt": "first", "spec": {"evaluation": {"type": "python", "assert": "not_empty"}}}
        first = service._case_hash(case)
        case["prompt"] = "second"
        self.assertNotEqual(first, service._case_hash(case))

    def test_csv_artifact_evaluator_checks_exact_content(self) -> None:
        with TemporaryDirectory() as temp_dir:
            datauser = Path(temp_dir)
            path = datauser / "report.csv"
            path.write_text("Name,Score\nAlice,10\n", encoding="utf-8")
            with patch("KoreFile.filesystem.get_datauser_root", return_value=datauser):
                result = service._check_csv_artifact({
                    "path": "report.csv",
                    "header": ["Name", "Score"],
                    "rows": [["Alice", "10"]],
                })
        self.assertTrue(result["passed"])

    def test_numeric_comparison_accepts_any_number_format(self) -> None:
        for text in ("12! = 479,001,600", "**479001600**", "4.79001600e8", "479001600.0", "479_001_600"):
            self.assertTrue(service._evaluate_assert("number_equals|479001600", text), text)
        self.assertFalse(service._evaluate_assert("number_equals|479001600", "The answer is 479001601"))
        self.assertTrue(service._evaluate_assert("number_equals|3.14||0.01", "pi is about 3.141"))
        self.assertTrue(service._evaluate_assert("all_numbers|0||1||13", "0, 1, 1, 2, 3, 5, 8, 13"))
        self.assertFalse(service._evaluate_assert("all_numbers|0||21", "0, 1, 1, 2"))
        self.assertTrue(service.numbers_equal("1,000", "1e3"))
        self.assertEqual(service.extract_numbers("2026-10-03"), [2026, 10, 3])

    def test_asserts_list_requires_every_assert_to_pass(self) -> None:
        case = {"id": "x", "prompt": "What is 2+2?", "spec": {"evaluation": {"type": "python", "asserts": ["number_equals|4", "not_contains|error"]}}}
        self.assertTrue(service._evaluate(case, "The answer is 4")[0])
        passed, detail = service._evaluate(case, "4 error")
        self.assertFalse(passed)
        self.assertEqual([item["passed"] for item in detail["asserts"]], [True, False])

    def test_judge_calls_korellm_directly(self):
        import io
        import json

        answer = io.BytesIO(b'{"answers":{"verdict":{"noul":0.95}}}')
        with patch.object(service, "get_suite_urls_map", return_value={"korellm": "http://hub/ui"}), \
             patch("urllib.request.urlopen", return_value=answer) as send:
            self.assertEqual(service._judge("Correct?", "Test", "Answer"), 0.95)
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "http://hub/api/inference")
        self.assertEqual(json.loads(request.data)["state"], {"prompt": "Test", "response": "Answer"})

    def test_judge_assert_uses_probability_threshold(self) -> None:
        case = {"id": "x", "prompt": "Capital of France?", "spec": {"evaluation": {"type": "python", "asserts": ["judge|answers", "judge|not_error||0.9"]}}}
        with patch.object(service, "_judge", side_effect=[0.95, 0.8]) as judge:
            passed, detail = service._evaluate(case, "Paris")
        self.assertFalse(passed)
        self.assertEqual([item["passed"] for item in detail["asserts"]], [True, False])
        self.assertEqual(detail["asserts"][1]["probability"], 0.8)
        self.assertIn("answer the prompt", judge.call_args_list[0].args[0])
        self.assertEqual(judge.call_args_list[0].args[1:], ("Capital of France?", "Paris"))

    def test_summary_counts_the_current_build(self) -> None:
        with (
            TemporaryDirectory() as tmp,
            patch.object(service, "DB_PATH", Path(tmp) / "results.sqlite3"),
            patch.object(service, "build_id", return_value="Build 1"),
            patch.object(service, "_ACTIVE", True),
            patch.object(service, "cases", return_value=[{"id": name, "prompt": name, "spec": {}} for name in ("a", "b", "c")]),
        ):
            conn = service._db()
            try:
                for name, state in (("a", "passed"), ("b", "timeout")):
                    conn.execute(
                        "INSERT INTO results (test_id, build_id, status, started_at, log_path, summary_json, case_hash) "
                        "VALUES (?, 'Build 1', ?, '2026-12-13', '', '{}', ?)",
                        (name, state, service._case_hash({"id": name, "prompt": name, "spec": {}})),
                    )
                conn.commit()
            finally:
                conn.close()
            result = service.summary()
        self.assertEqual({k: result[k] for k in ("build_id", "active", "total", "passed", "failed", "pending")}, {"build_id": "Build 1", "active": True, "total": 3, "passed": 1, "failed": 1, "pending": 1})

    def test_bootstrap_copies_legacy_exchange_to_an_individual_case(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            legacy = root / "legacy"
            legacy.mkdir()
            (legacy / "test_koredata_feed.json").write_text(
                '[{"exchange": "feed", "turns": [{"user": "find feeds", "assert": "not_empty"}]}]',
                encoding="utf-8",
            )
            with patch.object(service, "CASES_DIR", root / "cases"), patch.object(service, "LEGACY_CASES_DIR", legacy):
                service._bootstrap_legacy_cases()
                imported = service.cases()
        self.assertEqual(imported[0]["id"], "KoreDataFeed_001")
        self.assertEqual(imported[0]["spec"]["evaluation"]["assertions"], ["not_empty"])
