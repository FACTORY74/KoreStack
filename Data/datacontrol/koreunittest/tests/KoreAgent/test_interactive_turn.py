"""Interactive controller integration. No network calls or real side effects."""
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent" / "app"))

from agent.orchestration import engine
from agent.turn import actions
from agent.turn.catalogue import Menu
from agent.turn.context import window
from agent.turn.evidence import list_entries, review_source
from agent.turn.actions import Actions
from tool_result import ToolCallResult


CATALOG = [dict(name="get_datetime_data", skill_name="DateTime Skill"),
           dict(name="file_write", skill_name="FileAccess Skill"),
           dict(name="fetch_page_text", skill_name="koreliveweb"),
           dict(name="get_page_links", skill_name="koreliveweb")]


def reply(text="", calls=()):
    return NS(prompt_tokens=10, completion_tokens=2, tokens_per_second=12, call_id=99,
              response=json.dumps(text) if isinstance(text, dict) else text, tool_calls=list(calls))


def call(name, **args):
    return dict(id=name, type="function", function=dict(name=name, arguments=json.dumps(args)))


def output(name, value, **args):
    return ToolCallResult(name, name, "", args, value)


def tool(name):
    return dict(name=name, transport="http", purpose="test", parameters=dict(type="object", properties={}))


class InteractiveTurnTests(unittest.TestCase):
    def setUp(self):
        self.config = engine.OrchestratorConfig("test", 8192, 256, 5, {"skills": []})
        self.log    = Mock()
        self.model  = self.enterContext(patch.object(engine, "call_llm_chat"))
        self.action = self.enterContext(patch.object(actions, "execute_tool_call"))
        self.enterContext(patch("agent.turn.catalogue.skill_manager.get_tool", side_effect=tool))
        self.enterContext(patch("agent.turn.report_research"))
        self.enterContext(patch("agent.turn.store_last_run_state"))
        self.enterContext(patch.object(engine, "build_all_tool_catalog", return_value=CATALOG))
        self.enterContext(patch.object(engine, "get_static_system_info_string", return_value=""))
        self.enterContext(patch.object(actions, "auto_route_working_data_result", return_value=None))
        self.shadow = self.enterContext(patch.object(engine, "capture_shadow")).return_value

    def turn(self, first, responses, follow=False, **kwargs):
        self.model.side_effect = [reply(dict(first=first, objective="Test request", follow_up=follow,
                                             exact_words=0, json_instruction="")), *responses]
        return engine.orchestrate_prompt("Test request", self.config, self.log,
                                         working_data_visible_keys=[], quiet=True, **kwargs)

    def test_direct_uses_korechat_context_without_tools(self):
        history = [dict(role="user", content="prior request"), dict(role="assistant", content="prior reply")]
        answer = self.turn("direct", [reply("Done")], follow=True, conversation_history=history)
        self.assertEqual(answer, ("Done", 20, 4, True, 12))
        self.assertIn(history[0], self.model.call_args.kwargs["messages"])
        self.assertIsNone(self.model.call_args.kwargs["tools"])
        self.action.assert_not_called()
        self.shadow.finish.assert_called_once()

    def test_router_can_overselect_without_forcing_an_unwanted_action(self):
        result = self.turn("files", [reply("A polite draft"), reply({"sufficient": True})])
        self.assertEqual(result[:4], ("A polite draft", 30, 6, True))
        self.action.assert_not_called()

    def test_unconfirmed_operation_is_not_a_success(self):
        result = self.turn("files", [reply("Done"), reply({"sufficient": False}), reply("Done")])
        self.assertFalse(result[3])
        self.action.assert_not_called()

    def test_reformat_never_replays_an_operation(self):
        self.action.return_value = output("get_datetime_data", dict(day_name="Wednesday"))
        self.model.side_effect = [
            reply(dict(first="clock", objective="weekday", follow_up=False,
                       exact_words=1, json_instruction="invented instruction")),
            reply("It is Wednesday"), reply("Wednesday")]
        result = engine.orchestrate_prompt("One word", self.config, self.log, working_data_visible_keys=[])
        self.assertEqual(result[:4], ("Wednesday", 30, 6, True))
        self.action.assert_called_once()
        self.assertIsNone(self.model.call_args.kwargs["tools"])

    def test_directory_navigation_and_exact_filtering_in_one_turn(self):
        url = "https://example.org"
        self.action.side_effect = [
            output("get_page_links", [dict(url=url + "/all", text="All branches")], url=url),
            output("fetch_page_text", dict(final_url=url + "/all", content=
                   "# Sites\nLinked entries (title | labels)\nNorth | Open\nSouth | Closed\nWest | Open"))]
        result = self.turn("web", [reply(calls=[call("get_page_links", url=url)]),
                                   reply({"link": "read_1"}), reply({"subset": "Open"})])
        self.assertTrue(result[3])
        self.assertEqual(result[0], "- North\n- West\n\nSource: https://example.org/all")
        self.assertEqual(self.action.call_args.args[:2], ("fetch_page_text", {"url": url + "/all"}))

    def test_selected_schema_only_and_retry_without_dispatching_invented_name(self):
        self.action.return_value = output("get_page_links", [])
        result = self.turn("web", [reply(calls=[call("file_write")]),
                                    reply(calls=[call("get_page_links", url="https://example.org")]), reply("Empty")])
        self.assertTrue(result[3])
        self.assertEqual(self.action.call_count, 1)
        self.assertEqual(self.action.call_args.args[0], "get_page_links")
        first = self.model.call_args_list[1].kwargs["tools"]
        self.assertEqual({item["function"]["name"] for item in first}, {"get_page_links", "fetch_page_text", "open_tools"})
        self.assertNotIn("file_write", json.dumps(self.model.call_args_list[0].kwargs["response_format"]))

    def test_switch_group_and_duplicate_write(self):
        self.action.return_value = output("file_write", "saved")
        write = call("file_write", path="report.txt")
        result = self.turn("web", [reply(calls=[call("open_tools", groups=["files"])]),
                                     reply(calls=[write, write]), reply("Saved")])
        self.assertEqual(self.action.call_count, 1)
        self.assertFalse(result[3])
        self.assertNotIn("get_page_links", self.action.call_args.args[-1])

    def test_parameterless_clock_read_is_executed_before_answer(self):
        self.action.return_value = output("get_datetime_data", dict(day_name="Wednesday"))
        result = self.turn("clock", [reply("Wednesday")])
        self.assertEqual(result[:4], ("Wednesday", 20, 4, True))
        self.assertEqual(self.action.call_args.args[:2], ("get_datetime_data", {}))
        self.assertIn("Wednesday", self.model.call_args.kwargs["messages"][-1]["content"])

    def test_stop_prevents_a_second_action(self):
        def stop(*args):
            engine.request_stop_for_session("sample")
            return output("file_write", "success")
        self.action.side_effect = stop
        result = self.turn("files", [reply(calls=[call("file_write", path="one"), call("file_write", path="two")])],
                           bound_session_id="sample")
        self.assertEqual(self.action.call_count, 1)
        self.assertFalse(result[3])

    def test_reading_large_results_is_local(self):
        menu = Menu(CATALOG, self.config.skills_payload)
        menu.select(["clock"])
        state = Actions(menu, "test", self.log)
        self.action.return_value = output("get_datetime_data", "x" * 7200)
        text = state.perform(call("get_datetime_data"), state.definitions(), 1)
        self.assertIn("read_result", text)
        rest = state.perform(call("read_result", result=1, offset=6500), state.definitions(), 2)
        self.assertEqual(rest, "x" * 700)
        self.assertEqual(self.action.call_count, 1)

    def test_links_are_bounded_to_the_returned_site(self):
        decisions = Mock()
        decisions.ask.return_value = {"link": "read_2"}
        data = output("get_page_links", [dict(text="catalogue", url="https://example.org/list"),
                                          dict(text="outside", url="https://other.org/")], url="https://example.org")
        self.assertIsNone(review_source(decisions, "find", "find", data, True))
        decisions.ask.return_value = {"link": "read_1"}
        self.assertEqual(review_source(decisions, "find", "find", data, True), ("read", "https://example.org/list"))

    def test_directory_preserves_exact_titles_and_excludes_missing_labels(self):
        decisions = Mock()
        decisions.ask.return_value = {"subset": "Open"}
        page = "# Clinics\nLinked entries (title | labels)\nNorth A | Open\nSouth | Closed\nEast | Open"
        self.assertEqual(list_entries(decisions, "open clinics", "list", "https://example.org", page),
                         ("answer", "- North A\n- East\n\nSource: https://example.org"))
        self.assertIsNone(list_entries(decisions, "list", "list", "url", page + "[truncated]"))

    def test_context_keeps_request_and_complete_tool_pairs(self):
        messages = [dict(role="system", content="rules"), dict(role="user", content="x"*30000),
                    dict(role="user", content="latest"), dict(role="assistant", content="", tool_calls=[call("a")]),
                    dict(role="tool", content="result", tool_call_id="a")]
        self.assertEqual(window(messages, 2, 8192), [messages[0], *messages[2:]])
