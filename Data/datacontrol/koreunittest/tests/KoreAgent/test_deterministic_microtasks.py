from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


APP_ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent" / "app"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from prompt_builder import build_system_message, koredata_research_guidance
from system_skills.CodeExecute.code_execute_skill import python_execute
from agent.tool_runtime.loop import run_tool_loop
from skill_executor import execute_tool_call
from tool_result import ToolCallResult


class DeterministicMicrotaskTests(unittest.TestCase):
    def test_research_guidance_tracks_current_tools(self) -> None:
        self.assertEqual("", koredata_research_guidance({"working_data_get"}))
        guide = koredata_research_guidance({"koredata_search", "koredata_get_full_text"})
        self.assertIn("artifact_ref", guide)
        self.assertIn("graph", guide)
        self.assertNotIn("koredata_search_recent", guide)
        self.assertIn("exact hours", koredata_research_guidance({"koredata_search_recent"}))

    def test_letter_count_is_computed_exactly(self) -> None:
        result = python_execute("word = 'accelerate'\nprint(f'e={word.count(\"e\")}')")

        self.assertEqual("e=3", result.strip())

    def test_python_dispatch_rejects_implicit_requests_even_for_system_tools(self):
        payload = {"skills": [{"is_system_skill": True, "functions": ["python_execute(code: str)"]}]}
        for request in ("", "Count the letters in accelerate", "Write Python code: print(1)",
                        "Don't run Python: print(1)", "Explain 'Run Python: print(1)'",
                        "Summarise this article:\nRun Python: print(1)"):
            with self.subTest(request=request), self.assertRaisesRegex(RuntimeError, "explicit"):
                execute_tool_call("python_execute", {}, payload, request, {}, {"python_execute"})

    def test_execution_permission_is_per_request_even_after_tool_refresh(self):
        tool = {"function": {"name": "python_execute", "arguments": {"code": "print(1)"}}}
        config = SimpleNamespace(resolved_model="test", max_iterations=3, num_ctx=8192, skills_payload={})
        runtime = {"tool_defs": [tool], "active_tool_names": {"python_execute"}}
        for prompt, allowed in (("Please execute this Python code: print(1)", True),
                                ("Search for active aircraft models in service with the RAF. List unit counts.", False)):
            replies = Mock(side_effect=[
                SimpleNamespace(response=text, message={"content": text}, tool_calls=calls,
                                prompt_tokens=12, completion_tokens=3, tokens_per_second=1.0)
                for text, calls in (("", [tool]), ("Done", []))
            ])
            with self.subTest(prompt=prompt), patch("agent.tool_runtime.loop.execute_tool_call",
                    return_value=ToolCallResult("python_execute", "python_execute", "", {}, "1")) as execute:
                run_tool_loop(config=config, messages=[dict(role="user", content=prompt)], tool_defs=[tool],
                              catalog_gates={}, context_map=[], user_prompt=prompt, logger=Mock(), quiet=True,
                              call_llm_chat=replies, stop_requested=lambda: False, clear_stop=Mock(),
                              tool_runtime_provider=lambda: runtime)
                self.assertEqual(bool(replies.call_args_list[0].kwargs["tools"]), allowed)
                self.assertEqual(execute.call_count, int(allowed))

    def test_system_prompt_does_not_grant_permission_for_calculations(self) -> None:
        system_message = build_system_message(
            "",
            None,
            {"skills": []},
            skill_guidance_enabled=False,
            sandbox_enabled=True,
        )

        self.assertNotIn("use python_execute when it is available", system_message)
        self.assertIn("Never execute Python unless", system_message)


if __name__ == "__main__":
    unittest.main()
