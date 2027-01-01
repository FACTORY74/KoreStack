"""Regression tests for schema exposure, correction and routing diagnostics."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent" / "app"))

from agent.orchestration.selection import (
    ToolSelection, capability_groups, check_array_limits, concise_calls,
)
from agent.shadow.assessment import catalogue, compare, score_report
from agent.tool_runtime.recovery import ToolRequestNormalizationError
import korellm_client


def definition(name):
    return dict(type="function", function=dict(name=name, parameters=dict(properties={})))


class TurnSelectionTests(unittest.TestCase):
    def setUp(self):
        self.system = {"tools_catalog_list", "tools_active_add", "file_write", "working_data_get"}
        self.tools  = [definition(name) for name in sorted(self.system | {"koredata_research", "saved_tool"})]
        self.log    = Mock()
        self.focus  = ToolSelection(["koredata_research"], self.system, self.log)

    def test_projection_preserves_readers_saved_tools_and_discovery(self):
        first = self.focus.for_round(self.tools, [], 0, 1)
        self.assertEqual({t["function"]["name"] for t in first},
                         {"koredata_research", "working_data_get", "tools_catalog_list", "tools_active_add", "saved_tool"})
        self.assertEqual(self.focus.initial, 5)
        self.assertEqual(len(self.tools), 6)
        self.log.reset_mock()
        self.focus.for_round(self.tools, [], 0, 2)
        self.log.assert_not_called()
        discovered = [SimpleNamespace(function="tools_catalog_list")]
        self.assertEqual(self.focus.for_round(self.tools, discovered, 0, 3), self.tools)
        self.assertEqual(self.focus.for_round(self.tools, [], 1, 4), self.tools)
        self.assertEqual(self.focus.for_round([], discovered, 1, 5), [])

    def test_hidden_system_call_requires_retry_and_never_restores_blocked_tools(self):
        self.focus.for_round(self.tools, [], 0, 1)
        with self.assertRaises(ToolRequestNormalizationError):
            self.focus.check_offered("file_write")
        remaining = [tool for tool in self.tools if tool["function"]["name"] != "saved_tool"]
        self.assertEqual(self.focus.for_round(remaining, [], 0, 2), remaining)
        self.focus.check_offered("file_write")

    def test_no_plan_preserves_discovery(self):
        focus = ToolSelection([], self.system, self.log)
        self.assertEqual(focus.for_round(self.tools, [], 0, 1), self.tools)

    def test_array_limit_comes_from_actual_schema(self):
        tools = [definition("lookup")]
        tools[0]["function"]["parameters"]["properties"]["queries"] = dict(type="array", maxItems=4)
        args = dict(queries=list(range(6)))
        with self.assertRaisesRegex(ToolRequestNormalizationError, "at most 4 items, received 6"):
            check_array_limits("lookup", args, tools)
        self.assertEqual(len(args["queries"]), 6)
        check_array_limits("lookup", dict(queries=list(range(4))), tools)

    def test_category_report_preserves_every_binding_and_low_score(self):
        entries = [dict(name="lookup", skill_name="koredatagateway", param_names=["queries"]),
                   dict(name="read", skill_name="korelibrary"), dict(name="future", skill_name="New skill")]
        self.assertIn("queries", capability_groups(entries)["koredatagateway"]["lookup"])
        questions, index = catalogue(entries)
        answers = {key: dict(noul=0.0123) for key in questions}
        report = compare(questions, index, answers, [], ["read"], ["read"])
        self.assertEqual(report["category_tools"]["local_research"], ["lookup", "read"])
        self.assertEqual(sum(map(len, report["category_tools"].values())), len(entries))
        text = score_report(dict(report, decision_id=2, planned=[], successful=["read"]))
        self.assertIn("1.23% local_research -> lookup, read", text)
        self.assertIn("factual_research -> intent only", text)
        self.assertIn("Missed families: local_research", text)

    def test_short_log_is_scoped_to_foreground_turn(self):
        with patch.object(korellm_client, "request", return_value=dict(call_id=42)) as request, \
             patch.object(korellm_client, "log_to_session") as log:
            with concise_calls():
                korellm_client.infer("chat")
                self.assertFalse(request.call_args.args[2]["include_log"])
                self.assertIn("call=42", log.call_args.args[0])
            korellm_client.infer("chat")
            self.assertTrue(request.call_args.args[2]["include_log"])
