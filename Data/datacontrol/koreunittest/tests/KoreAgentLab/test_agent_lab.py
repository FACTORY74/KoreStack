"""Exercise the lab without a live model, tool dispatch or production database."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from KoreAgentLab import evaluation, execution, server
from KoreAgentLab.store import Store


def fixture():
    cat = evaluation.Catalogue({"skills": []}, False, registered_skills=[])
    for name in ("archive", "library"):
        schema = dict(name="find_" + name, description="Search " + name, parameters={"type": "object"})
        cat.add(name, "Search " + name, [dict(type="function", function=schema)])
    case = dict(story={"headline": "Offshore wind project"}, skill="archive", target="find_archive",
                status="pending")
    return cat, case


class LabTests(unittest.TestCase):
    def setUp(self):
        space = tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.root = Path(space.name)

    def test_sampling_deduplicates_and_covers_distinct_skills(self):
        cat, _ = fixture()
        news = [dict(headline="Wind", url="https://site/article?x=1"),
                dict(headline=" WIND "), dict(headline="Same page", url="https://site/article"),
                dict(headline="Solar")]
        cases = list(evaluation.sample(news, cat.groups, 10, 25))
        self.assertEqual(cases, list(evaluation.sample(news, cat.groups, 10, 25)))
        self.assertEqual({c["skill"] for c in cases}, set(cat.groups))
        self.assertEqual(len(cases), 2)

    def test_execution_defaults_and_news_compatibility(self):
        options = server.Batch()
        self.assertEqual(options.suite, "execution")
        self.assertEqual(options.count, len(execution.PROMPTS))
        self.assertEqual(server.Batch(count=2, probe=False).suite, "news")
        with TestClient(server.create_app(self.root)) as client:
            self.assertEqual(client.get("/api/tests").json(), execution.PROMPTS)
            self.assertEqual(client.post("/api/batches", json={"target": "python_execute"}).status_code, 422)

    def test_fixed_execution_uses_native_call_and_checks_real_file(self):
        cat = evaluation.Catalogue({"skills": []}, False, registered_skills=[])
        cat.add("files", "Write a file", [dict(type="function", function=dict(
            name="file_write", parameters=dict(type="object", required=["path", "content"],
                properties={"path": {"type": "string"}, "content": {"type": "string"}})))])
        case = execution.fixed_cases(cat, "file_write")[0]
        requests = []

        def respond(request):
            data = json.loads(request.content)
            requests.append(data["job"])
            if data["kind"] == "decision":
                self.assertEqual(data["state"]["request"], execution.PROMPTS["file_write"])
                return httpx.Response(200, json=dict(model="decision", answers={"files": {"noul": .9}}))
            args = dict(path="status.txt", content="Ready for review")
            call = dict(function=dict(name="file_write", arguments=json.dumps(args)))
            return httpx.Response(200, json=dict(model="chat", message=dict(tool_calls=[call])))

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            evaluation.evaluate(client, cat, case, True, lambda: None, set())
        self.assertEqual(requests, ["select", "propose"])
        self.assertTrue(case["execution"]["ran"])
        self.assertTrue(case["execution"]["verified"])
        self.assertEqual(case["status"], "pass")
        case["extra"] = ["other"]
        evaluation.grade(case, True)
        self.assertEqual(case["status"], "review")
        store = Store(self.root / "lab.sqlite3")
        store.initialise()
        batch = store.start(0, 1, True, "execution")
        store.save(batch, 0, case)
        store.finish(batch, "complete")
        stats = store.report()["tools"][0]
        self.assertEqual((stats["requested"], stats["ran"], stats["verified"]), (1, 1, 1))
        store.start(0, 1, True, "news")
        self.assertEqual(store.report()["tools"], [])

    def test_all_fixture_results_and_wrong_content(self):
        payload = evaluation.load_skills_payload(evaluation.AGENT / "system_skills/skills_catalog.json")
        cat = evaluation.Catalogue(payload, False, registered_skills=[])
        for case in execution.fixed_cases(cat):
            name = case["target"]
            with self.subTest(tool=name):
                args = dict(execution.FILE_TESTS[name].example) if name in execution.FILE_TESTS else {}
                if "path" in args:
                    args["path"] = "/" + args["path"]
                call = dict(function=dict(name=name, arguments=args))
                schemas = cat.groups[case["skill"]]
                self.assertTrue(execution.dispatch(case, [call], schemas)["verified"])
                if name == "file_cd":
                    pwd = execution.fixed_cases(cat, "file_pwd")[0]
                    check = dict(function=dict(name="file_pwd", arguments={}))
                    self.assertTrue(execution.dispatch(pwd, [check], cat.groups[pwd["skill"]])["verified"])
                if name == "file_write":
                    args["content"] = "Wrong"
                    result = execution.dispatch(case, [call], schemas)
                    self.assertTrue(result["ran"])
                    self.assertFalse(result["verified"])

    def test_unmatched_duplicate_unoffered_or_invalid_calls_never_run(self):
        case = dict(target="file_read", fixed=True, extra=[], offered=["file_read"], proposed=[])
        schema = [dict(function=dict(name="file_read", parameters=dict(
            type="object", properties={"path": {"type": "string"}}, required=["path"])))]
        match = dict(function=dict(name="file_read", arguments=dict(path="brief.txt")))
        with patch.object(execution.subprocess, "run") as worker:
            for calls, offered in [
                ([], schema), ([match], []), ([match, match], schema),
                ([dict(function=dict(name="file_write"))], schema),
                ([dict(function=dict(name="file_read", arguments=dict(path="../brief.txt")))], schema),
            ]:
                case["execution"] = execution.dispatch(case, calls, offered)
                evaluation.grade(case, True)
                self.assertFalse(case["execution"]["ran"])
                self.assertEqual(case["status"], "review")
            worker.assert_not_called()

    def test_dry_run_keeps_expected_answer_out_of_selector_and_never_dispatches(self):
        cat, case = fixture()
        calls = []
        prompt = "Find the wind project in my archived material."

        def respond(request):
            self.assertEqual(request.url.path, "/api/inference")
            data = json.loads(request.content)
            self.assertEqual(data["priority"], 4)
            calls.append(data["job"])
            if data["job"] == "generate":
                reply = dict(response=json.dumps(dict(prompt=prompt)))
            elif data["job"] == "validate":
                reply = dict(response=json.dumps(dict(valid=True, reason="Specific archive request")))
            elif data["kind"] == "decision":
                self.assertEqual(data["state"], dict(request=prompt, summary="", history=[], evidence=[],
                                                     working_data=""))
                reply = dict(answers={"archive": {"noul": .5}, "library": {"noul": .1}})
            else:
                self.assertEqual(data["tools"], cat.groups["archive"])
                self.assertEqual(data["messages"][-1]["content"], prompt)
                reply = dict(message=dict(tool_calls=[dict(function=dict(name="find_archive"))]))
            return httpx.Response(200, json=dict(model="fake", **reply))

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            evaluation.evaluate(client, cat, case, True, lambda: None, set())
            self.assertEqual(case["status"], "pass")
            self.assertEqual(calls, ["generate", "validate", "select", "propose"])
            calls.clear()
            evaluation.evaluate(client, cat, fixture()[1], False, lambda: None, set())
            self.assertEqual(calls, ["generate", "validate", "select"])

    def test_rejected_prompt_is_never_scored(self):
        cat, case = fixture()
        responses = iter([dict(prompt="What is wind?"), dict(valid=False, reason="No archive needed")])
        def reply(request):
            return httpx.Response(200, json=dict(model="test", response=json.dumps(next(responses))))
        with httpx.Client(transport=httpx.MockTransport(reply)) as client:
            evaluation.evaluate(client, cat, case, True, lambda: None, set())
        self.assertEqual(case["status"], "skipped")
        self.assertNotIn("scores", case)

    def test_restart_preserves_review_and_separates_modes(self):
        store = Store(self.root / "lab.sqlite3")
        store.initialise()
        batch = store.start(1, 2, True)
        with self.assertRaises(sqlite3.IntegrityError):
            store.start(2, 1, True)
        _, case = fixture()
        case.update(assessment="Valid prompt", offered=["find_archive"], proposed=["other"], extra=[])
        evaluation.grade(case, True)
        store.save(batch, 0, case)
        store.initialise()
        report = store.report()
        self.assertEqual(report["history"][0]["status"], "interrupted")
        self.assertEqual(report["cases"][0]["status"], "review")
        stats = {row["name"]: row for row in report["tools"]}
        self.assertEqual(stats["find_archive"]["offered"], 1)
        self.assertEqual(stats["find_archive"]["requested"], 0)
        self.assertEqual(stats["other"]["unexpected"], 1)
        store.start(3, 1, False)
        self.assertEqual(store.report()["tools"], [])

    def test_api_limits_cancellation_and_infrastructure_errors(self):
        with TestClient(server.create_app(self.root)) as client:
            self.assertEqual(client.get("/health/ready").status_code, 200)
            self.assertEqual(client.post("/api/batches", json={"count": 51}).status_code, 422)
            with patch.object(server, "run"):
                batch = client.post("/api/batches", json={"count": 1}).json()["id"]
                self.assertEqual(client.post("/api/batches", json={}).status_code, 409)
                client.post(f"/api/batches/{batch}/stop")
                self.assertEqual(client.get("/api/report").json()["history"][0]["status"], "stopping")
        with TestClient(server.create_app(self.root)) as client:
            with patch.object(server, "prepare", side_effect=ValueError("No headlines")), self.assertLogs():
                client.post("/api/batches", json={})
            report = client.get("/api/report").json()
            self.assertEqual(report["history"][0]["status"], "failed")
            self.assertFalse(report["tools"])
