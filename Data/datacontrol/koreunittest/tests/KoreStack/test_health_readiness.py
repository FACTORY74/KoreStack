import io
import json
import os
import sys
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

KORESTACK_APP = str(Path(os.environ["KORESTACK_ROOT"]) / "KoreStack")
if KORESTACK_APP not in sys.path:
    sys.path.insert(0, KORESTACK_APP)

from KoreCommon.service_app import register_endpoint_manifest
from KoreCommon.suite_paths import get_suite_urls_map
from KoreStack.dashboard import _service_state
from KoreStack.endpoint_explorer import service_targets
from KoreStack.main import (
    SERVICE_META, build_child_env, build_services, load_suite_config, probe_service_health, resolve_services,
)


class _Response:
    def __init__(self, payload, status=200):
        self.status = status
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, _limit):
        return self._body


class ServiceReadinessTests(unittest.TestCase):
    def test_llm_launch_and_discovery_use_configured_origin(self):
        config = load_suite_config()
        config["services"]["korellm"].update(host="192.0.2.3", port=39019, enabled=True)
        config["services"]["koreagent"]["enabled"] = True
        origin = "http://192.0.2.3:39019"
        services = build_services(config)
        for selection in ("all", "koreagent,korellm"):
            order = [spec.slug for spec in resolve_services(selection, services)]
            self.assertLess(order.index("korellm"), order.index("koreagent"))
        self.assertEqual(services["korellm"].health_url, origin + "/health/ready")
        self.assertEqual(services["korellm"].url, origin + "/ui")
        targets = service_targets(config, "http://localhost")
        self.assertEqual([t["base_url"] for t in targets if t["key"] == "korellm"], [origin])
        urls = json.loads(build_child_env(config)["KORE_SUITE_URLS"])
        self.assertEqual(urls["korellm"], origin + "/ui")
        self.assertEqual(urls["koreagent"], services["koreagent"].url)
        with patch.dict(os.environ, {"KORE_SUITE_URLS": ""}), patch(
            "KoreCommon.suite_paths.load_suite_config", return_value=config
        ):
            self.assertEqual(get_suite_urls_map()["korellm"], urls["korellm"])

    def test_disabled_llm_is_not_launched_or_advertised(self):
        config = load_suite_config()
        config["services"]["korellm"]["enabled"] = False
        self.assertNotIn("korellm", build_services(config))
        self.assertNotIn("korellm", json.loads(build_child_env(config)["KORE_SUITE_URLS"]))
        self.assertNotIn("korellm", [t["key"] for t in service_targets(config, "http://localhost")])
        with patch.dict(os.environ, {"KORE_SUITE_URLS": ""}), patch(
            "KoreCommon.suite_paths.load_suite_config", return_value=config
        ):
            self.assertNotIn("korellm", get_suite_urls_map())

    def test_shared_health_routes_report_liveness_and_degraded_readiness(self):
        app = FastAPI()
        register_endpoint_manifest(
            app,
            service_key="example",
            service_label="Example",
            readiness_getter=lambda: {
                "status": "degraded",
                "dependencies": {"store": {"status": "degraded"}},
            },
        )
        client = TestClient(app)

        live = client.get("/health/live")
        ready = client.get("/health/ready")

        self.assertEqual(live.status_code, 200)
        self.assertEqual(live.json()["status"], "alive")
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(ready.json()["status"], "degraded")
        self.assertIn("dependencies", ready.json())

    def test_starting_readiness_returns_service_unavailable(self):
        app = FastAPI()
        register_endpoint_manifest(
            app,
            service_key="example",
            service_label="Example",
            readiness_getter=lambda: {"status": "starting"},
        )

        response = TestClient(app).get("/health/ready")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "starting")

    def test_stack_uses_the_standard_readiness_url(self):
        config = {
            "network": {"host": "127.0.0.1"},
            "services": {
                slug: {"port": 30000 + index, "enabled": True}
                for index, slug in enumerate(SERVICE_META)
            },
        }

        services = build_services(config)

        self.assertTrue(services)
        self.assertTrue(all(service.health_url.endswith("/health/ready") for service in services.values()))

    def test_supervisor_distinguishes_ready_degraded_and_unknown_responses(self):
        cases = (
            ({"status": "ready"}, "ready"),
            ({"status": "degraded"}, "degraded"),
            ({"message": "legacy response"}, "reachable"),
        )
        for payload, expected in cases:
            with self.subTest(payload=payload), patch(
                "KoreStack.main.urllib.request.urlopen",
                return_value=_Response(payload),
            ):
                reachable, readiness, _ = probe_service_health("http://127.0.0.1:29600/health/ready")

            self.assertTrue(reachable)
            self.assertEqual(readiness, expected)

    def test_http_starting_response_is_reachable_but_not_ready(self):
        response = urllib.error.HTTPError(
            "http://127.0.0.1:29600/health/ready",
            503,
            "Starting",
            Message(),
            io.BytesIO(b'{"status":"starting"}'),
        )
        with patch("KoreStack.main.urllib.request.urlopen", side_effect=response):
            reachable, readiness, _ = probe_service_health("http://127.0.0.1:29600/health/ready")

        self.assertTrue(reachable)
        self.assertEqual(readiness, "starting")

    def test_dashboard_labels_readiness_states_separately(self):
        for readiness, expected in (
            ("ready", ("up", "Ready", "success")),
            ("degraded", ("degraded", "Degraded", "warning")),
            ("reachable", ("reachable", "Reachable", "warning")),
        ):
            with self.subTest(readiness=readiness):
                result = _service_state({
                    "readiness": readiness,
                    "reachable": True,
                    "running": True,
                })
                self.assertEqual(result, expected)


if __name__ == "__main__":
    unittest.main()
