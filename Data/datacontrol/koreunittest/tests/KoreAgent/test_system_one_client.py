# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Focused tests for typed KoreLLM decisions.
# ====================================================================================================

from __future__ import annotations

import sys
import unittest
import os
from pathlib import Path
from unittest.mock import patch


APP_ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2" / "app"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import korellm_client


class SystemOneClientTests(unittest.TestCase):
    def test_call_posts_typed_request_and_normalises_usage(self) -> None:
        response = {
            "model": "clef:27b",
            "answers": {"harm": {"type": "noul", "noul": 0.996}},
            "prompt_tokens": 12, "completion_tokens": 1,
        }
        with patch.object(korellm_client, "request", return_value=response) as request:
            result = korellm_client.call_system_one(
                state="send_email(to=all-customers)",
                questions={"harm": {"type": "noul", "instructions": "Could this cause harm?"}},
            )

        self.assertEqual(result.answers["harm"]["noul"], 0.996)
        self.assertEqual(result.usage, {"input_tokens": 12, "output_tokens": 1})
        payload = request.call_args.args[2]
        self.assertEqual(payload["kind"], "decision")
        self.assertNotIn("timeout", payload)
        self.assertNotIn("model", payload)

    def test_rejects_a_question_without_instructions(self) -> None:
        with self.assertRaisesRegex(ValueError, "requires instructions"):
            korellm_client.call_system_one(
                state="test",
                questions={"route": {"type": "choice", "criteria": {"a": None, "b": None}}},
            )


if __name__ == "__main__":
    unittest.main()
