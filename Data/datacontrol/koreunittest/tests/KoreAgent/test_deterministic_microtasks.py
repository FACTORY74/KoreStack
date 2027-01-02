from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


APP_ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2" / "app"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from system_skills.CodeExecute.code_execute_skill import python_execute
from skill_executor import execute_tool_call


class DeterministicMicrotaskTests(unittest.TestCase):
    def test_execution_permission_is_per_request(self):
        args = {"code": "print(1)"}
        payload = {"skills": []}
        gates = {"python_execute": ("code_execute_skill.py", "python_execute")}
        with patch("skill_executor.skill_manager.get_tool", return_value=None), \
             patch("skill_executor._load_callable_from_module_path") as load:
            load.return_value.return_value = "1"
            execute_tool_call("python_execute", args, payload, "Run Python: print(1)", gates)
            with self.assertRaisesRegex(RuntimeError, "explicit"):
                execute_tool_call("python_execute", args, payload, "Calculate 1", gates)
            load.return_value.assert_called_once_with(**args)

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


if __name__ == "__main__":
    unittest.main()
