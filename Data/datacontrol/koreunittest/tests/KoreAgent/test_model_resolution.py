"""KoreAgent2 mirrors KoreLLM's selection without resolving aliases or falling back."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2" / "app"))

with patch.dict(os.environ, MAF_SKIP_AUTO_VENV="1"):
    import main

from api import state
import korellm_client


class ModelResolutionTests(unittest.TestCase):
    def test_startup_uses_gateway_selection_and_limit_not_local_defaults(self):
        previous = state.get_startup_state_snapshot()
        self.addCleanup(state.set_startup_state_snapshot, previous)
        settings = {"model": "local", "max_predict": 13, "ctx": 4096, "seed": 21, "seed_enabled": True}
        responses = [
            {"chat_model": "selected", "decision_model": "decision", "max_output_tokens": 512},
            {"models": ["other", "selected", "decision"]},
        ]
        with patch.object(main, "load_runtime_config", return_value=settings), \
             patch.object(main, "load_skills_payload", return_value={}), \
             patch.object(main, "run_api_mode") as serve, \
             patch.object(korellm_client, "get_suite_urls_map", return_value={"korellm": "http://gateway"}), \
             patch.object(korellm_client, "request", side_effect=responses), \
             patch.object(sys, "argv", ["main.py", "--agentport", "8050"]):
            main._run(main.parse_main_args(), Mock(), Path("unused"))
            startup = serve.call_args.kwargs
            config = startup["config"]
            self.assertEqual(startup["port"], 8050)
            self.assertEqual(config.resolved_model, "")
            self.assertEqual(config.system_one_model, "")
            self.assertEqual(korellm_client.get_request_options(), {"seed": 21})
            startup["background_startup"]()
            self.assertEqual(config.resolved_model, "selected")
            self.assertEqual(config.system_one_model, "decision")
            self.assertEqual(config.num_ctx, 4096)
            self.assertEqual(config.max_predict, 512)
            self.assertEqual(state.get_startup_state_snapshot()["service_status"], "ready")

    def test_chat_only_gateway_is_not_ready(self):
        config = main.OrchestratorConfig("", 4096, 0, 10, {})
        with patch.object(korellm_client, "request", side_effect=[
            {"chat_model": "chat", "decision_model": ""}, {"models": ["chat"]},
        ]):
            with self.assertRaisesRegex(RuntimeError, "requires a decision model"):
                main.check_llm_dependency(config)

    def test_unavailable_selection_never_falls_back_to_first_model(self):
        config = main.OrchestratorConfig("", 4096, 0, 10, {})
        with patch.object(korellm_client, "get_active_host", return_value="http://gateway"), \
             patch.object(korellm_client, "request", side_effect=[
                 {"chat_model": "missing", "decision_model": ""},
                 {"models": ["available"]},
             ]):
            with self.assertRaisesRegex(RuntimeError, "missing"):
                main.check_llm_dependency(config)
        self.assertEqual(config.resolved_model, "missing")
