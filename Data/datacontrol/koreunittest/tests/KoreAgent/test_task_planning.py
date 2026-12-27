"""Run-local model decisions, bounded reads and tool availability."""
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent" / "app"))

from agent.orchestration.planning import Decisions, decode, REVIEW
from agent.tool_runtime.retrieval import RetrievalAttempts
from system_skills.WorkingData.collections import service
from tool_result import ToolCallResult
from web_tools_state import unavailable_web_tools


class TaskPlanningTests(unittest.TestCase):
    def setUp(self):
        self.response = dict(mode="execute", objective="Solve the task", tools=["custom_lookup", "made_up"],
                             approach=["Check records"], constraints=[], completion_criteria=["Results checked"],
                             requires_tool=False, exact_words=0, json_only=False, source_links=False, publish_now=False, answer="")
        self.call = Mock()
        self.decisions = Decisions(self.call, SimpleNamespace(num_ctx=8192, resolved_model="test"), Mock())

    def plan(self, prompt, binding=""):
        self.call.return_value = SimpleNamespace(response=json.dumps(self.response), prompt_tokens=30,
                                                completion_tokens=20, tokens_per_second=1.0)
        return self.decisions.interpret(prompt, [{"name": "custom_lookup"}], [], "", [], binding, "")

    def test_unfamiliar_capability_is_selected_without_keyword_matching(self):
        plan = self.plan("Please do the same again.")
        self.assertEqual(["custom_lookup"], plan["tools"])
        self.assertEqual(30, self.decisions.prompt_tokens)

    def test_empty_checklist_keeps_research_requirements_without_authorising_delivery(self):
        request = "List active RAF aircraft models and unit counts."
        self.response.update(completion_criteria=[], requires_tool=True, source_links=True)
        plan = self.plan(request)
        self.assertEqual(plan["completion_criteria"], [request])
        self.assertTrue(plan["requires_tool"] and plan["source_links"])
        self.assertEqual(plan["tools"], ["custom_lookup"])
        self.response.update(publish_now=True)
        with self.assertRaises(ValueError):
            self.plan(request, "webchat_cron_test")

    def test_rate_limit_skips_other_paths_on_same_host_only_for_this_run(self):
        attempts = RetrievalAttempts()
        fetch = "fetch_page_text"
        args = {"url": "https://en.wikipedia.org/wiki/Royal_Airforce"}
        other = {"url": "https://EN.wikipedia.org/wiki/List_of_RAF_squadrons"}
        for code in (404, 429):
            failure = {"status": "error", "error": {"code": "http_error", "message": f"HTTP {code}"}}
            attempts.record(fetch, "a", ToolCallResult(fetch, fetch, "", args, failure, status="error"), 1)
            self.assertEqual(bool(attempts.rate_limit_notice(fetch, other)), code == 429)
        self.assertIn("429", attempts.rate_limit_notice("get_page_links", other))
        self.assertFalse(attempts.rate_limit_notice(fetch, {"url": "https://raf.mod.uk"}))
        self.assertFalse(RetrievalAttempts().rate_limit_notice(fetch, other))

    def test_web_navigation_without_a_provider_is_visible_before_and_after_selection(self):
        from system_skills.ToolSelection import tool_selection_skill as selection

        names = ["get_page_links", "fetch_page_text", "search_web", "search_web_text"]
        skill = dict(name="koreliveweb", selection_description="Live web", tools=[dict(name=n) for n in names])
        with (patch.object(selection, "get_web_skills_enabled", return_value=True),
              patch.object(selection.skill_manager, "list_skills", return_value=[skill]),
              patch.object(selection, "load_skills_payload", return_value={"skills": []}),
              patch.object(selection, "promote_selected_tools", return_value={"evicted": []})):
            for enabled in (False, True):
                with patch("web_tools_state._providers_available", return_value=enabled):
                    found = selection.skills_search("web")["skills"]
                    selected = selection.select_skills(["koreliveweb"])
                self.assertEqual(selected["activated_tools"], names if enabled else names[:2])
                self.assertEqual("unavailable" in found[0]["description"], not enabled)
                self.assertEqual("web_availability" in selected, not enabled)

    def test_quoted_commands_can_be_discussed_without_execution(self):
        self.response.update(mode="direct", tools=[], answer="This is an example.")
        plan = self.plan("Explain 'publish the newsletter, search KoreData, add to graph, count CSV rows'")
        self.assertEqual("direct", plan["mode"])
        self.assertEqual([], plan["tools"])

    def test_scheduled_publication_requires_intent_and_binding(self):
        self.assertFalse(self.plan("publish email", "webchat_cron_test")["publish_now"])
        self.response["publish_now"] = True
        self.assertFalse(self.plan("go ahead")["publish_now"])
        self.assertTrue(self.plan("go ahead", "webchat_cron_test")["publish_now"])

    def test_invalid_decisions_cannot_approve_or_execute(self):
        with self.assertRaises(ValueError):
            decode('{"complete":"false","issues":[],"next_action":""}', REVIEW)
        self.response.update(mode="direct", answer="I did it.")
        with self.assertRaises(ValueError):
            self.plan("Any prompt")

    def test_required_tool_is_checked_before_streaming_a_claim(self):
        from agent.tool_runtime.loop import run_tool_loop

        def reply(text, calls=None):
            return SimpleNamespace(response=text, message={"content": text}, tool_calls=calls or [],
                                   prompt_tokens=12, completion_tokens=3, tokens_per_second=1.0)

        tool = {"function": {"name": "custom_lookup", "arguments": {}}}
        self.response.update(requires_tool=True, exact_words=2)
        self.call.side_effect = [
            reply("Invented result"), reply("", [tool]), reply("Here is the result"), reply("Correct result"),
            reply('{"complete":true,"issues":[],"next_action":""}'),
        ]
        output = ToolCallResult("custom_lookup", "custom_lookup", "", {}, {"value": "Correct result"})
        stream = Mock()
        config = SimpleNamespace(resolved_model="test", max_iterations=5, num_ctx=8192, skills_payload={"skills": []})
        with patch("agent.tool_runtime.loop.execute_tool_call", return_value=output) as execute:
            result = run_tool_loop(
                config=config, messages=[dict(role="user", content="Do that again.")],
                tool_defs=[tool], catalog_gates={}, context_map=[], user_prompt="Do that again.",
                logger=Mock(), quiet=True, call_llm_chat=self.call, stop_requested=lambda: False,
                clear_stop=Mock(), decisions=self.decisions, plan=self.response, on_token=stream,
            )
        self.assertEqual(result[:4], ("Correct result", 60, 15, True))
        execute.assert_called_once()
        stream.assert_called_once_with("Correct result")

    def test_cache_deduplicates_within_and_between_batches(self):
        records = [{"artifact_ref": "a"}, {"artifact_ref": "a"}, {"artifact_ref": "b"}]
        with patch.object(service, "_fetch_full_text_payload", return_value={"body": "article"}) as fetch:
            for run in range(2):
                token = service.run_full_text.set({})
                try:
                    for batch in (records, records[1:]):
                        rows, failures = service._expand_records_with_full_text(batch, base_url="https://example.org")
                        self.assertFalse(failures)
                        self.assertEqual(len(rows), len(batch))
                    self.assertEqual(fetch.call_count, 2 * (run + 1))
                finally:
                    service.run_full_text.reset(token)

    def test_unavailable_tools_and_repeated_failures(self):
        with patch("web_tools_state._providers_available", return_value=False):
            self.assertEqual(unavailable_web_tools(True), {"search_web", "search_web_text"})
        attempts = RetrievalAttempts()
        name = "koredata_research"
        out = ToolCallResult(name, name, "", {}, {"error": "offline"})
        attempts.record(name, "a", out, 1)
        self.assertFalse(attempts.blocked)
        attempts.record(name, "b", out, 2)
        self.assertIn(name, attempts.blocked)
        self.assertFalse(RetrievalAttempts().blocked)
