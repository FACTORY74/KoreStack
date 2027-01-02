# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Unit tests for config-controlled KoreLLM temperature and seed request options.
# ====================================================================================================

from __future__ import annotations

import json
import sys
import tempfile
import unittest
import os
from pathlib import Path
from unittest.mock import patch


APP_ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2" / "app"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import korellm_client as client
from agent.orchestration import engine
from utils import workspace_utils


class SamplingOptionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(client.configure_sampling_options, **client.get_sampling_config())

    def test_disabled_sampling_options_are_not_sent(self) -> None:
        client.configure_sampling_options(
            temperature         = 0.2,
            temperature_enabled = False,
            seed                = 42,
            seed_enabled        = False,
        )

        options = client.get_request_options()

        self.assertNotIn("temperature", options)
        self.assertNotIn("seed", options)

    def test_enabled_sampling_options_are_sent_and_round_trip(self) -> None:
        client.configure_sampling_options(
            temperature         = 0.2,
            temperature_enabled = True,
            seed                = 42,
            seed_enabled        = True,
        )

        options = client.get_request_options()

        self.assertEqual(options["temperature"], 0.2)
        self.assertEqual(options["seed"], 42)
        self.assertEqual(
            client.get_sampling_config(),
            {
                "temperature":         0.2,
                "temperature_enabled": True,
                "seed":                42,
                "seed_enabled":        True,
            },
        )

    def test_runtime_defaults_preserve_sampling_options(self) -> None:
        # Sampling defaults are now loaded from the agent and suite configuration.
        client.configure_sampling_options(0.3, True, 101, True)
        settings = client.get_sampling_config()
        with tempfile.TemporaryDirectory() as directory:
            defaults_path = Path(directory) / "koreagent_config.json"
            defaults_path.write_text(json.dumps(settings), encoding="utf-8")
            with patch.object(workspace_utils, "get_agent_config_file", return_value=defaults_path), \
                 patch.object(workspace_utils, "get_suite_defaults_file", return_value=Path(directory) / "suite.json"):
                saved = workspace_utils.load_runtime_config.__wrapped__()

        self.assertEqual(saved["temperature"], 0.3)
        self.assertTrue(saved["temperature_enabled"])
        self.assertEqual(saved["seed"], 101)
        self.assertTrue(saved["seed_enabled"])

    def test_orchestration_header_formats_unset_sampling_options(self) -> None:
        client.configure_sampling_options(0.8, True, 0, False)

        parameters = engine._format_sampling_parameters()

        self.assertEqual(parameters, "temp: 0.8 | seed: unset")
