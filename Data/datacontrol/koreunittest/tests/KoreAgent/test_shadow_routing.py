"""Shadow observations must be disposable and have no influence on execution."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(os.environ["KORESTACK_ROOT"])
sys.path.insert(0, str(ROOT / "KoreAgent" / "app"))

from agent import shadow
from agent.orchestration import engine
from agent.shadow import transport
from input_layer.slash_commands import handle
from utils.runtime_logger import SessionLogger

CATALOG = [
    dict(name="koredata_search", skill_name="koredatagateway"),
    dict(name="file_read", skill_name="FileAccess Skill"),
    dict(name="unseen_tool", skill_name="Future Skill", description="Inspect a new resource"),
]


class ShadowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "run.log"
        self.path.touch()
        self.addCleanup(shadow.forget_shadow, "example")

    def command(self, action):
        messages = []
        ctx = NS(session_id="example", output=lambda text, level: messages.append(text))
        self.assertTrue(handle("/shadow " + action, ctx))
        return messages[0]

    def capture(self, session="example"):
        return shadow.capture_shadow("kc_conv_7", dict(external_id="webchat_" + session),
                                     "test prompt", CATALOG, [], "", [], "", NS(file_path=self.path))

    def wait(self):
        self.assertTrue(shadow._worker.acquire(timeout=3))
        shadow._worker.release()

    def report(self):
        return json.loads(self.path.read_text(encoding="utf-8").split("[shadow] ")[-1])

    def test_opt_in_scope_and_revocation(self):
        self.assertIs(self.capture(), shadow._OFF)
        self.command("on")
        self.assertIs(self.capture("other"), shadow._OFF)
        pending = self.capture()
        self.command("off")
        self.command("on")
        with patch.object(transport, "decide") as decide:
            pending.finish(True, ())
            self.wait()
            decide.assert_not_called()
        shadow.forget_shadow("example")
        self.assertIs(self.capture(), shadow._OFF)

    def test_compare_successes_separately_from_attempts(self):
        self.command("on")
        obs = self.capture()
        obs.planned(dict(mode="execute", tools=["file_read"]),
                    NS(call_id=44, prompt_tokens=23, completion_tokens=16))
        scores = {k: dict(noul=float(k == "files")) for k in obs.questions}
        outputs = [NS(function="file_read", is_error=True), NS(function="koredata_search", is_error=False)]
        with patch.object(transport, "local_counts", return_value={"pages": 12}), \
             patch.object(transport, "decide", return_value=(scores, dict(decision_id=45))) as decide:
            obs.finish(True, outputs)
            self.wait()
        state, questions, planner = decide.call_args.args
        self.assertEqual(planner, 44)
        self.assertEqual(state["cached_source_counts"], {"pages": 12})
        self.assertNotIn("file_read", json.dumps(state))
        self.assertIn("Future Skill", json.dumps(questions))
        report = self.report()
        self.assertEqual(report["missed"], ["local_research"])
        self.assertEqual(report["unused"], ["files"])
        self.assertEqual(report["planner_missed"], ["local_research"])
        self.assertIn("Missed 1 of 1", self.command("status"))
        self.assertNotIn("test prompt", self.path.read_text())

    def test_failure_isolated_no_retry(self):
        self.command("on")
        with patch.object(transport, "local_counts", return_value={}), \
             patch.object(transport, "decide", side_effect=RuntimeError("private detail")) as decide:
            self.capture().finish(False, ())
            self.wait()
            decide.assert_called_once()
        self.assertEqual(self.report()["status"], "failed")
        self.assertNotIn("private detail", self.path.read_text())

    def test_busy_and_stopped(self):
        self.command("on")
        obs = self.capture()
        called = []
        obs.on_stop(lambda: called.append(True))()
        self.assertEqual(called, [True])
        obs.finish(False, ())
        with shadow._worker:
            self.capture().finish(True, ())
        self.assertIn("skipped 2", self.command("status"))

    def test_limit_and_invalid_score(self):
        entries = [dict(skill_name=str(i), name=str(i)) for i in range(80)]
        questions, index = shadow.catalogue(entries + CATALOG)
        self.assertEqual(len(questions), 64)
        self.assertIn("local_research", questions)
        scores = {key: dict(noul=0) for key in questions}
        scores["files"]["noul"] = float("nan")
        with self.assertRaises(ValueError):
            shadow.compare(questions, index, scores, [], [], [])

    def test_direct_answer_and_accounting_unchanged(self):
        self.command("on")
        config = engine.OrchestratorConfig("test", 8192, 256, 2, {"skills": []})
        with SessionLogger(self.path) as logger, \
             patch.object(engine, "build_all_tool_catalog", return_value=CATALOG), \
             patch.object(engine, "store_last_run_state"), \
             patch.object(engine, "get_static_system_info_string", return_value=""), \
             patch.object(engine.Decisions, "interpret", return_value=dict(mode="direct", answer="Hello")), \
             patch.object(transport, "local_counts", return_value={}), \
             patch.object(transport, "decide", side_effect=TimeoutError):
            result = engine.orchestrate_prompt("Hi", config, logger, quiet=True, managed_task=True,
                                               working_data_visible_keys=[], bound_session_id="example")
            self.wait()
        self.assertEqual(result, ("Hello", 0, 0, True, 0))
        self.assertEqual(self.report()["mode"], "direct")

    def test_execution_uses_original_tools_even_when_shadow_selects_none(self):
        self.command("on")
        config = engine.OrchestratorConfig("test", 8192, 256, 2, {"skills": []})
        plan   = dict(mode="execute", tools=["file_read"])
        defs   = [dict(type="function", function=dict(name="file_read"))]
        result = ("Done", 123, 45, True, 11)
        output = NS(function="file_read", is_error=False)
        runtime = dict(active_local_payload=config.skills_payload, active_registered_defs=defs,
                       active_tool_names={"file_read"}, missing_selected=[], all_known_tool_names={"file_read"})
        scores = {key: dict(noul=0) for key in shadow.catalogue(CATALOG)[0]}
        with (
            SessionLogger(self.path) as logger,
            patch.object(engine, "build_all_tool_catalog", return_value=CATALOG),
            patch.object(engine, "store_last_run_state"),
            patch.object(engine, "get_static_system_info_string", return_value=""),
            patch.object(engine.Decisions, "interpret", return_value=plan),
            patch.object(engine, "derive_active_tool_runtime", return_value=runtime),
            patch.object(engine, "get_tool_schema_revision", return_value=1),
            patch.object(engine, "_prompt_builder_build_system_message", return_value="test"),
            patch.object(engine, "_tool_loop_format_tool_outputs", return_value=""),
            patch.object(engine, "_working_data_list", return_value=""),
            patch.object(engine, "_tool_loop_run_tool_loop", return_value=(*result, [output])) as loop,
            patch.object(transport, "local_counts", return_value={}),
            patch.object(transport, "decide", return_value=(scores, dict(decision_id=99))),
        ):
            response = engine.orchestrate_prompt("Read file", config, logger, quiet=True, managed_task=True,
                                                 working_data_visible_keys=[], bound_session_id="example")
            self.wait()
        self.assertEqual(loop.call_args.kwargs["tool_defs"], defs)
        self.assertEqual(loop.call_args.kwargs["plan"], plan)
        self.assertEqual(response, result)
        self.assertEqual(self.report()["missed"], ["files"])

    def test_cached_coverage_excludes_unhealthy_and_private_fields(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from KoreData.KoreDataGateway.app.coverage import register_coverage
        cards = [dict(slug="feeds", healthy=True, stats=dict(total_entries=0, private="hidden")),
                 dict(slug="library", healthy=False, stats=dict(total_books=42))]
        app = FastAPI()
        register_coverage(app, lambda: cards)
        self.assertEqual(TestClient(app).get("/api/coverage").json(), {"counts": {"total_entries": 0}})
        with patch.object(transport, "get_suite_urls_map", return_value={"koredatagateway": "http://example"}), \
             patch.object(transport, "urlopen", side_effect=TimeoutError):
            self.assertEqual(transport.local_counts(), {})
