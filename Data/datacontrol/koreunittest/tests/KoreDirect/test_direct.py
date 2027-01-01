"""Verify single-turn requests without contacting a provider."""
import json
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from KoreDirect import server


class DirectTests(unittest.TestCase):
    def setUp(self):
        self.sent = []

        def reply(request):
            if request.url.path == "/api/config":
                self.assertEqual(request.url.params["effective"], "true")
                return httpx.Response(200, json={"chat_model": "chat", "decision_model": "", "other": "hidden"})
            self.assertEqual(request.url.path, "/api/inference")
            body = json.loads(request.content)
            self.sent.append(body)
            if body["kind"] == "decision":
                return httpx.Response(200, json={"answers": {"q": {"noul": 0.9}}})
            return httpx.Response(200, text='{"token":"ok"}\n{"result":{"response":"ok"}}\n')

        client = httpx.AsyncClient
        self.enterContext(patch.object(server, "get_suite_urls_map", return_value={"korellm": "http://hub/ui"}))
        self.enterContext(patch.object(server.httpx, "AsyncClient",
                                       side_effect=lambda **kw: client(transport=httpx.MockTransport(reply), **kw)))
        self.api = self.enterContext(TestClient(server.app))

    def test_fresh_prompt_and_stream(self):
        for text in ("first", "  second\n"):
            response = self.api.post("/api/run", json={"kind": "chat", "text": text})
            self.assertEqual(response.status_code, 200)
            self.assertEqual([json.loads(line) for line in response.iter_lines()],
                             [{"token": "ok"}, {"result": {"response": "ok"}}])
            self.assertEqual(self.sent[-1], dict(source="KoreDirect", job="Prompt test", priority=2,
                             kind="chat", stream=True, messages=[dict(role="user", content=text)]))
        self.assertEqual(len(self.sent), 2)

    def test_decision(self):
        questions = {"q": {"type": "noul", "instructions": "Is this a question?"}}
        response = self.api.post("/api/run", json=dict(kind="decision", text="How?", questions=questions))
        self.assertEqual(response.json()["result"]["answers"]["q"]["noul"], 0.9)
        self.assertEqual(self.sent, [dict(source="KoreDirect", job="Prompt test", priority=2,
                                          kind="decision", state="How?", questions=questions)])

    def test_no_overrides_history_or_empty_requests(self):
        for key in ("model", "tools", "messages", "history"):
            response = self.api.post("/api/run", json={"kind": "chat", "text": "x", key: "override"})
            self.assertEqual(response.status_code, 422)
        for body in (dict(kind="decision", text="x"), dict(kind="chat", text=" ")):
            self.assertEqual(self.api.post("/api/run", json=body).status_code, 422)
        self.assertFalse(self.sent)

    def test_service_and_effective_models(self):
        self.assertEqual(self.api.get("/health/ready").json()["service"], "koredirect")
        self.assertEqual(self.api.get("/api/models").json(), {"chat": "chat", "decision": ""})
        self.assertIn("/static/direct.js", self.api.get("/ui").text)
        self.assertIn('currentService: "koredirect"', self.api.get("/static/direct.js").text)
        registry = self.api.get("/ui-elements/assets/js/icons.js").text
        self.assertRegex(registry, r"koredirect:\s+brain,")
        self.assertRegex(registry, r"koretex:\s+brain,")
        self.assertIn("brain-svgrepo-com", registry)
        self.assertEqual(self.api.get("/__endpoint_manifest").json()["service"]["key"], "koredirect")
