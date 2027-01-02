"""Regression tests for schema exposure, correction and routing diagnostics."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2" / "app"))

from agent.orchestration.selection import check_array_limits, concise_calls
from agent.tool_runtime.recovery import ToolRequestNormalizationError
import korellm_client


def definition(name):
    return dict(type="function", function=dict(name=name, parameters=dict(properties={})))


class TurnSelectionTests(unittest.TestCase):
    def test_array_limit_comes_from_actual_schema(self):
        tools = [definition("lookup")]
        tools[0]["function"]["parameters"]["properties"]["queries"] = dict(type="array", maxItems=4)
        args = dict(queries=list(range(6)))
        with self.assertRaisesRegex(ToolRequestNormalizationError, "at most 4 items, received 6"):
            check_array_limits("lookup", args, tools)
        self.assertEqual(len(args["queries"]), 6)
        check_array_limits("lookup", dict(queries=list(range(4))), tools)

    def test_short_log_is_scoped_to_foreground_turn(self):
        with patch.object(korellm_client, "request", return_value=dict(call_id=42)) as request, \
             patch.object(korellm_client, "log_to_session") as log:
            with concise_calls():
                korellm_client.infer("chat")
                self.assertFalse(request.call_args.args[2]["include_log"])
                self.assertIn("call=42", log.call_args.args[0])
            korellm_client.infer("chat")
            self.assertTrue(request.call_args.args[2]["include_log"])
