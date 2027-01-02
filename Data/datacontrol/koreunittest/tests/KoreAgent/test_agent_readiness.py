"""Readiness follows current dependencies without hiding service failures."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient


sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2" / "app"))

from api import startup, state
from input_layer.routes_status import register_status_routes


class AgentReadinessTests(unittest.TestCase):
    def setUp(self):
        self.previous = state.get_startup_state_snapshot()
        state.set_startup_state_snapshot({
            "service_status": "ready",
            "message": "Ready",
            "started_at": "2026-12-14T00:00:00",
            "dependencies": {
                "llm": {"status": "ready", "detail": "Models available"},
                "korechat": {"status": "ready", "detail": "Connected"},
            },
        })

    def tearDown(self):
        state.set_startup_state_snapshot(self.previous)

    def test_dependency_failure_and_recovery_update_readiness(self):
        state.update_startup_state(dependencies={"llm": {"status": "degraded", "detail": "Offline"}})
        failed = state.get_startup_state_snapshot()
        self.assertEqual(failed["service_status"], "degraded")
        self.assertEqual(failed["message"], "Running with degraded dependencies")
        state.update_startup_state(dependencies={"llm": {"status": "ready", "detail": "Recovered"}})
        recovered = state.get_startup_state_snapshot()
        self.assertEqual(recovered["service_status"], "ready")
        self.assertEqual(recovered["message"], "Ready")
        self.assertEqual(recovered["dependencies"]["llm"]["detail"], "Recovered")
        self.assertEqual(recovered["started_at"], "2026-12-14T00:00:00")

    def test_pending_dependency_stays_starting_and_other_failures_stay_degraded(self):
        state.update_startup_state(dependencies={"korechat": {"status": "pending"}})
        self.assertEqual(state.get_startup_state_snapshot()["service_status"], "starting")
        state.update_startup_state(dependencies={"llm": {"status": "degraded"}})
        self.assertEqual(state.get_startup_state_snapshot()["service_status"], "degraded")
        state.update_startup_state(dependencies={"llm": {"status": "ready"}})
        self.assertEqual(state.get_startup_state_snapshot()["service_status"], "starting")
        state.update_startup_state(dependencies={"korechat": {"status": "disabled"}})
        self.assertEqual(state.get_startup_state_snapshot()["service_status"], "ready")

    def test_service_failure_is_not_cleared_by_dependency_recovery(self):
        state.update_startup_state(service_status="degraded", message="Background startup failed")
        state.update_startup_state(dependencies={"llm": {"status": "ready"}})
        snapshot = state.get_startup_state_snapshot()
        self.assertEqual(snapshot["service_status"], "degraded")
        self.assertEqual(snapshot["message"], "Background startup failed")

    def test_monitor_recovers_when_korellm_changes_selection(self):
        shutdown = Mock()
        shutdown.is_set.side_effect = [False, False, True]
        snapshots = []
        shutdown.wait.side_effect = lambda _: snapshots.append(state.get_startup_state_snapshot())
        config = startup.OrchestratorConfig("", 1024, 0, 10, {})
        with patch.object(startup, "korellm_client") as client:
            client.get_active_host.return_value = "http://korellm"
            client.models.return_value = ["chat", "decision"]
            selections = iter(["missing", "decision"])

            def sync(current):
                current.resolved_model = "chat"
                current.system_one_model = next(selections)

            client.sync_config.side_effect = sync
            startup._monitor_llm_dependency(shutdown=shutdown, config=config)

        failed, recovered = snapshots
        self.assertEqual(failed["service_status"], "degraded")
        self.assertIn("missing", failed["dependencies"]["llm"]["detail"])
        self.assertEqual(failed["dependencies"]["llm"]["consecutive_failures"], 1)
        self.assertEqual(recovered["service_status"], "ready")
        self.assertEqual(recovered["dependencies"]["llm"]["consecutive_failures"], 0)

    def test_api_status_uses_the_same_readiness_as_health_snapshot(self):
        app = FastAPI()
        register_status_routes(
            app,
            provider_status=lambda *, include_resident: {"model": "chat", "llm_running": True},
            get_active_num_ctx=lambda: 1024,
            get_active_max_predict=lambda: 128,
            get_sampling_config=lambda: {},
            get_sandbox_enabled=lambda: True,
            get_web_skills_enabled=lambda: False,
            get_startup_state=state.get_startup_state_snapshot,
            get_version_text=lambda: "test",
        )
        with TestClient(app) as client:
            for status in ("ready", "degraded", "ready"):
                state.update_startup_state(dependencies={"llm": {"status": status}})
                response = client.get("/api/status").json()
                snapshot = state.get_startup_state_snapshot()
                self.assertEqual(response["status"], snapshot["service_status"])
                self.assertEqual(response["message"], snapshot["message"])
            state.update_startup_state(service_status="unready", message="Service failed")
            self.assertEqual(client.get("/api/status").json()["status"], "unready")


if __name__ == "__main__":
    unittest.main()
