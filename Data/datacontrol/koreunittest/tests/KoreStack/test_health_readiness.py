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
from KoreStack.dashboard import _service_state, html_page
from KoreStack.endpoint_explorer import service_targets
from KoreStack.main import (
    SERVICE_URL_ALIASES, SERVICE_META, StackManager, build_child_env, build_services, get_stack_paths,
    load_suite_config, probe_service_health, resolve_services,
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
    def test_default_agent_and_bulk_service_selection(self):
        config = load_suite_config()
        services = build_services(config)
        self.assertNotIn("koreagent", services)
        self.assertEqual(services["koreagent2"].health_url, "http://127.0.0.1:29622/health/ready")
        self.assertNotIn("koreagent", json.loads(build_child_env(config)["KORE_SUITE_URLS"]))
        self.assertNotIn("koreagent", [t["key"] for t in service_targets(config, "http://localhost")])

        legacy = config["services"]["koreagent"]
        legacy.pop("enabled")
        self.assertNotIn("koreagent", build_services(config))
        legacy["enabled"] = True
        services = build_services(config)
        with self.assertRaisesRegex(SystemExit, "Unknown service selection: koreagent"):
            resolve_services("koreagent", services)
        for selection in ("all", ""):
            order = [spec.slug for spec in resolve_services(selection, services)]
            self.assertNotIn("koreagent", order)
            self.assertIn("koreagent2", order)
            self.assertIn("koreagentnetwork", order)

    def test_agent2_launch_and_discovery_are_independent_of_agent(self):
        config = load_suite_config()
        config["services"]["koreagent2"].update(host="192.0.2.4", port=39022, enabled=True)
        services = build_services(config)
        spec = services["koreagent2"]
        origin = "http://192.0.2.4:39022"
        self.assertEqual(spec.url, origin + "/")
        self.assertEqual(spec.health_url, origin + "/health/ready")
        for selection in ("all", "koreagent2,korellm,korechat"):
            order = [s.slug for s in resolve_services(selection, services)]
            self.assertLess(order.index("korechat"), order.index("koreagent2"))
            self.assertLess(order.index("korellm"), order.index("koreagent2"))
        env = build_child_env(config)
        self.assertEqual(env["KOREAGENT2_HOST"], "192.0.2.4")
        self.assertNotEqual(env["KOREAGENT2_DATA_DIR"], env["KOREAGENT_DATA_DIR"])
        with (
            patch("KoreStack.main.threading.Thread.start"),
            patch("KoreStack.main.port_accepts_tcp", return_value=False),
            patch("KoreStack.main.open"),
            patch("KoreStack.main.subprocess.Popen") as spawn,
        ):
            manager = StackManager(resolve_services("all", services), env, get_stack_paths(config), spec.cwd)
            self.assertIsNone(manager.get_service_spec("koreagent"))
            manager.start_service("koreagent2")
            self.assertEqual(spawn.call_args.kwargs["env"]["KOREAGENT2_PORT"], "39022")
            self.assertEqual(spawn.call_args.kwargs["cwd"], str(Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent2"))
        urls = json.loads(env["KORE_SUITE_URLS"])
        self.assertNotIn("koreagent", urls)
        self.assertEqual(urls["koreagent2"], spec.url)
        targets = service_targets(config, "http://localhost")
        self.assertEqual([t["base_url"] for t in targets if t["key"] == "koreagent2"], [origin])
        with patch.dict(os.environ, {"KORE_SUITE_URLS": ""}), patch(
            "KoreCommon.suite_paths.load_suite_config", return_value=config
        ):
            self.assertEqual(get_suite_urls_map()["koreagent2"], spec.url)
            self.assertNotIn("koreagent", get_suite_urls_map())
            config["services"]["koreagent2"]["enabled"] = False
            self.assertNotIn("koreagent2", get_suite_urls_map())
            self.assertNotIn("koreagent2", build_services(config))
            config["services"]["koreagent"]["enabled"] = True
            self.assertNotIn("koreagent", build_services(config))
            with patch.dict(os.environ, {"KORE_SUITE_URLS": '{"koreagent":"http://localhost:29601/"}'}):
                self.assertNotIn("koreagent", get_suite_urls_map())

    def test_direct_panel_and_launch(self):
        from unittest.mock import Mock

        config = load_suite_config()
        config["services"]["koredirect"].update(host="192.0.2.3", port=39021, enabled=True)
        services = build_services(config)
        spec = services["koredirect"]
        origin = "http://192.0.2.3:39021"
        self.assertEqual(spec.url, origin + "/ui")
        self.assertEqual(spec.health_url, origin + "/health/ready")
        self.assertEqual(json.loads(build_child_env(config)["KORE_SUITE_URLS"])["koredirect"], spec.url)
        for selection in ("all", "koredirect,korellm"):
            order = [s.slug for s in resolve_services(selection, services)]
            self.assertLess(order.index("korellm"), order.index("koredirect"))
        manager = Mock()
        manager.snapshot.return_value = dict(
            stack=dict(metrics=dict(running=1, selected=1, reachable=1), paths={}, services=[spec.slug],
                       uiElementsMounted=True),
            services=[dict(slug=spec.slug, description=spec.description, url=spec.url, label=spec.label,
                           readiness="ready")],
        )
        ui = Path(os.environ["KORESTACK_ROOT"]) / "KoreUI"
        page = html_page(manager, "http://localhost", ui / "KoreStack/static",
                         ui / "UIElements/assets", SERVICE_URL_ALIASES)
        self.assertIn('data-service-card="koredirect"', page)
        self.assertIn('data-suite-icon="koredirect"', page)
        self.assertIn('href="' + spec.url + '"', page)
        self.assertIn('aria-label="Core Services"', page)
        self.assertNotIn('aria-label="Supporting Services"', page)

    def test_dashboard_groups_service_cards_once_in_display_order(self):
        from unittest.mock import Mock

        core       = ("koreagent2", "koredirect", "korechat")
        supporting = ("korellm", "koreliveweb", "koretest2", "koreunittest", "koreagentlab")
        slugs      = (supporting[0], *core, *supporting[1:])
        manager    = Mock()
        manager.snapshot.return_value = dict(
            stack=dict(metrics=dict(running=0, selected=len(slugs), reachable=0), paths={},
                       services=slugs, uiElementsMounted=True),
            services=[dict(slug=slug, label=slug, description="", url=f"http://{slug}/",
                           running=False, reachable=False) for slug in slugs],
        )
        ui   = Path(os.environ["KORESTACK_ROOT"]) / "KoreUI"
        page = html_page(manager, "http://localhost", ui / "KoreStack/static",
                         ui / "UIElements/assets", SERVICE_URL_ALIASES)
        panels = page.split('aria-label="Core Services"', 1)[1].split('aria-label="Supporting Services"', 1)
        for panel, expected in zip(panels, (core, supporting), strict=True):
            cards = [part.split('"', 1)[0] for part in panel.split('data-service-card="')[1:]]
            self.assertEqual(list(expected), cards)

    def test_agent_lab_supporting_card_opens_configured_service(self):
        from unittest.mock import Mock

        config = load_suite_config()
        config["services"]["koreagentlab"].update(enabled=True, host="192.0.2.3", port=39023)
        services = resolve_services("all", build_services(config))
        lab = next(spec for spec in services if spec.slug == "koreagentlab")
        manager = Mock()
        manager.snapshot.return_value = dict(
            stack=dict(metrics=dict(running=1, selected=1, reachable=1), paths={},
                       services=[lab.slug], uiElementsMounted=True),
            services=[dict(slug=lab.slug, label=lab.label, url=lab.url, description=lab.description,
                           readiness="ready")],
        )
        ui = Path(os.environ["KORESTACK_ROOT"]) / "KoreUI"
        page = html_page(manager, "http://localhost", ui / "KoreStack/static",
                         ui / "UIElements/assets", SERVICE_URL_ALIASES)
        self.assertNotIn('aria-label="Core Services"', page)
        self.assertIn('aria-label="Supporting Services"', page)
        self.assertIn('href="http://192.0.2.3:39023/" aria-label="Open KoreAgentLab"', page)

    def test_llm_launch_and_discovery_use_configured_origin(self):
        config = load_suite_config()
        config["services"]["korellm"].update(host="192.0.2.3", port=39019, enabled=True)
        config["services"]["koreagent2"]["enabled"] = True
        origin = "http://192.0.2.3:39019"
        services = build_services(config)
        order = [spec.slug for spec in resolve_services("koreagent2,korellm", services)]
        self.assertLess(order.index("korellm"), order.index("koreagent2"))
        self.assertEqual(services["korellm"].health_url, origin + "/health/ready")
        self.assertEqual(services["korellm"].url, origin + "/ui")
        targets = service_targets(config, "http://localhost")
        self.assertEqual([t["base_url"] for t in targets if t["key"] == "korellm"], [origin])
        urls = json.loads(build_child_env(config)["KORE_SUITE_URLS"])
        self.assertEqual(urls["korellm"], origin + "/ui")
        self.assertEqual(urls["koreagent2"], services["koreagent2"].url)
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
