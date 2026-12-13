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
from KoreStack.dashboard import _service_state
from KoreStack.main import SERVICE_META, build_services, probe_service_health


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
