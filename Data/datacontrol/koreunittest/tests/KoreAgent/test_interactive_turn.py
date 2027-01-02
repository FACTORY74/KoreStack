"""Agent2 turn boundaries, without model calls or external operations."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2" / "app"))

from agent.orchestration import engine
from agent.turn import actions
from agent.turn.context import window
from agent.tool_runtime.retrieval import RetrievalAttempts
from KoreAgent2 import catalogue, turn
from test_agent2 import decision, reply, skill
from tool_result import ToolCallResult


class InteractiveTurnTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(engine, "get_static_system_info_string", return_value=""))
        self.enterContext(patch.object(catalogue, "unavailable_web_tools", return_value=set()))
        self.enterContext(patch.object(catalogue.skill_manager, "list_skills", return_value=[
            skill("Files", "file_write", "file_read"),
        ]))
        self.enterContext(patch.object(turn, "store_last_run_state"))
        self.enterContext(patch.object(turn, "call_system_one", return_value=decision(files=1)))
        self.chat = self.enterContext(patch.object(turn, "call_llm_chat"))
        self.execute = self.enterContext(patch.object(actions, "execute_tool_call"))
        self.execute.return_value = ToolCallResult("file_write", "file_write", "", {}, "saved")

    def prompt(self, rounds=3):
        config = engine.OrchestratorConfig("test", 8192, 256, rounds, {"skills": []})
        return engine.orchestrate_prompt("Save report", config, Mock(), working_data_visible_keys=[],
                                         bound_session_id="sample", quiet=True)

    def test_stop_prevents_a_second_action(self):
        def stop(*args):
            self.assertTrue(engine.request_stop_for_session("sample"))
            return self.execute.return_value

        self.execute.side_effect = stop
        self.chat.return_value = reply("", "file_write", "file_read")
        result = self.prompt()
        self.execute.assert_called_once()
        self.assertFalse(result[3])
        self.assertIn("stopped", result[0])

    def test_duplicate_write_is_not_replayed_after_transport_failure(self):
        self.execute.side_effect = TimeoutError("unknown outcome")
        self.chat.side_effect = [reply("", "file_write"), reply("", "file_write"), reply("Saved")]
        self.assertFalse(self.prompt()[3])
        self.execute.assert_called_once()
        self.assertIn("Already attempted", self.chat.call_args.kwargs["messages"][-1]["content"])

    def test_tool_round_limit_stops_before_next_dispatch(self):
        self.chat.side_effect = [reply("", "file_write"), reply("", "file_read")]
        result = self.prompt(rounds=1)
        self.assertFalse(result[3])
        self.assertIn("round limit", result[0])
        self.execute.assert_called_once()


def test_context_keeps_request_and_complete_tool_pairs():
    messages = [dict(role="system", content="rules"), dict(role="user", content="x"*30000),
                dict(role="user", content="latest"), dict(role="assistant", content="", tool_calls=[dict(id="a")]),
                dict(role="tool", content="result", tool_call_id="a")]
    assert window(messages, 2, 8192) == [messages[0], *messages[2:]]


def test_rate_limit_skips_only_same_host_for_current_turn():
    attempts = RetrievalAttempts()
    result = ToolCallResult("fetch_page_text", "fetch_page_text", "", {"url": "https://example.org/a"},
                            {"error": {"message": "HTTP 429"}})
    attempts.record("fetch_page_text", "key", result, 1)
    args = {"url": "https://example.org/b"}
    assert "HTTP 429" in attempts.rate_limit_notice("get_page_links", args)
    assert not attempts.rate_limit_notice("get_page_links", {"url": "https://other.org/"})
    assert not RetrievalAttempts().rate_limit_notice("get_page_links", args)
