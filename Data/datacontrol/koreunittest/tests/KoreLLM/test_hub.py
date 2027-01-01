import asyncio
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from KoreLLM.app.activity import Activity, summarise
from KoreLLM.app.config import Settings
from KoreLLM.app.scheduler import Rejected, Scheduler
from KoreLLM.app.server import create_app


def settings():
    return Settings(base_url="http://localhost:11434", chat_model="local", decision_model="decision")


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "requests.db"
        self.calls = []
        self.release = threading.Event()
        self.addCleanup(self.release.set)

        def provider(config, request, callback):
            self.calls.append(request["job"])
            if not self.release.wait(4):
                raise TimeoutError("Blocked provider")
            if request["job"] == "failure":
                raise RuntimeError("fixture failure")
            return {"prompt_tokens": 5, "completion_tokens": 3, "response": "private-result"}

        self.scheduler = Scheduler(Activity(self.path), settings(), provider)

    def submit(self, name, priority, timeout=900):
        return self.scheduler.submit(dict(job=name, priority=priority, kind="chat", source="test",
                                          messages=[{"content": "private-input"}], queue_timeout=timeout))

    async def test_spare_capacity_never_queues_or_ages(self):
        scheduler = self.scheduler
        def spare():
            return scheduler.submit(dict(job="spare", priority=4, kind="chat", source="test",
                                         opportunistic=True, messages=[], queue_timeout=1))
        scheduler.paused = True
        with self.assertRaises(Rejected):
            spare()
        scheduler.paused = False
        active = spare()
        urgent = self.submit("foreground", 1)
        with self.assertRaises(Rejected):
            spare()
        self.assertEqual(list(scheduler.waiting), [urgent.key])
        self.release.set()
        await asyncio.gather(active.future, urgent.future)
        self.assertEqual(self.calls, ["spare", "foreground"])
        with self.assertRaises(Rejected):
            spare()
        scheduler.last_demand = time.monotonic() - 30
        scheduler.forecast = dict(observations=3, demand_fraction=0.6, model="local",
                                  bucket=int(time.time() // 900) * 900)
        with self.assertRaises(Rejected):
            spare()
        scheduler.last_demand -= 100
        await spare().future

    async def test_capacity_ignores_missing_and_background_samples(self):
        sample = self.scheduler.history.sample
        now = 1782691200
        for week in (3, 2, 1):
            for _ in range(40):
                sample(now - week * 604800, "local", week == 1, False, week == 2)
        current = sample(now, "local", False, False, False)
        self.assertEqual(current["observations"], 3)
        self.assertAlmostEqual(current["demand_fraction"], 1 / 3)
        self.assertEqual(sample(now, "other", True, False, False)["observations"], 0)

    async def test_switch_waits_for_all_slots_even_after_failure(self):
        scheduler = self.scheduler
        scheduler.settings.concurrency = 2

        def provider(config, request, callback):
            if request["job"] == "failure":
                raise RuntimeError("fixture failure")
            if not self.release.wait(4):
                raise TimeoutError("Blocked provider")
            return {"model": config["chat_model"]}

        scheduler.infer = provider
        failed = self.submit("failure", 1)
        running = self.submit("running", 1)
        scheduler.saved = scheduler.settings.model_copy(update={"chat_model": "small"})
        next_call = self.submit("next", 1)
        try:
            with self.assertRaises(Rejected):
                await failed.future
            self.assertIn(next_call.key, scheduler.waiting)
        finally:
            self.release.set()
        self.assertEqual((await running.future)["model"], "local")
        self.assertEqual((await next_call.future)["model"], "small")

    async def test_priority_fifo_and_ageing_without_preemption(self):
        first = self.submit("first", 4)
        background = self.submit("low", 4)
        aged = self.submit("old", 4)
        aged.created -= 361
        one = self.submit("chat1", 1)
        two = self.submit("chat2", 1)
        self.assertFalse(self.scheduler.cancel(first.key))
        self.release.set()
        await asyncio.gather(*(t.future for t in (first, background, aged, one, two)))
        self.assertEqual(self.calls, ["first", "old", "chat1", "chat2", "low"])
        self.assertEqual(self.scheduler.history.snapshot(900)["tokens"], 40)
        self.assertNotIn("private-", json.dumps(self.scheduler.history.snapshot(900)))
        log = self.scheduler.history.detail(first.key)["log"]
        self.assertIn("private-input", log)
        self.assertIn("private-result", log)
        self.assertNotIn("chat2", log)

    async def test_paused_queue_cancellation_and_expiration(self):
        self.scheduler.paused = True
        waiting = self.submit("cancelled", 3)
        expiry = self.submit("expired", 4, 0.02)
        chat = self.submit("interactive", 1)
        self.assertTrue(self.scheduler.cancel(waiting.key))
        self.release.set()
        await chat.future
        for ticket, code in ((waiting, 409), (expiry, 504)):
            with self.assertRaises(Rejected) as error:
                await ticket.future
            self.assertEqual(error.exception.code, code)
            self.assertIn("private-input", self.scheduler.history.detail(ticket.key)["log"])
        self.assertEqual(self.calls, ["interactive"])
        self.assertEqual(self.scheduler.history.snapshot(900)["queue"], [])

    async def test_failed_call_releases_capacity(self):
        self.scheduler.settings.concurrency = 2
        tickets = [self.submit(job, 2) for job in ("failure", "second", "third")]
        self.assertEqual(len(self.scheduler.active), 2)
        self.assertEqual(len(self.scheduler.waiting), 1)
        self.release.set()
        with self.assertRaises(Rejected):
            await tickets[0].future
        await asyncio.gather(tickets[1].future, tickets[2].future)
        self.assertCountEqual(self.calls, ["failure", "second", "third"])
        self.assertEqual(self.scheduler.history.snapshot(900)["failed"], 1)

    async def test_arrivals_wait_for_model_management(self):
        self.scheduler.managing = True
        ticket = self.submit("interactive", 1)
        self.assertIn(ticket.key, self.scheduler.waiting)
        self.assertFalse(self.scheduler.active)
        self.scheduler.managing = False
        self.release.set()
        self.scheduler.dispatch()
        await ticket.future
        self.assertEqual(self.calls, ["interactive"])

    async def test_restart_records_interruption_without_replaying_requests(self):
        self.scheduler.paused = True
        ticket = self.submit("interrupted", 4)
        history = Activity(self.path).snapshot(900)
        self.assertEqual(history["calls"][0]["status"], "interrupted")
        self.assertFalse(history["active"] or history["queue"] or self.calls)
        self.assertIn("interrupted", self.scheduler.history.detail(ticket.key)["log"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE calls SET ended=1")
        self.assertIsNone(Activity(self.path).detail(ticket.key))
        self.scheduler.detach(ticket)


class HubTests(unittest.TestCase):
    def test_model_switch_saves_immediately_and_retargets_waiting_not_running(self):
        entered, release = threading.Event(), threading.Event()
        used = []

        def infer(config, payload, on_token):
            used.append((config["chat_model"], payload["model"]))
            entered.set()
            if not release.wait(5):
                raise TimeoutError("fixture stalled")
            return {"response": "ok"}

        with tempfile.TemporaryDirectory() as name, patch("KoreLLM.app.providers.infer", infer):
            root = Path(name)
            path = root / "settings.json"
            settings().save(path)
            with TestClient(create_app(root)) as client:
                scheduler = client.app.state.scheduler

                def submit(kind):
                    return scheduler.submit(dict(kind=kind, source="test", job=kind, priority=2,
                                                 queue_timeout=60, prompt="example"))

                try:
                    active = client.portal.call(submit, "chat")
                    self.assertTrue(entered.wait(2))
                    waiting = client.portal.call(submit, "generate")
                    self.assertEqual(client.patch("/api/config", json={"concurrency": 2}).status_code, 409)
                    for model in ("medium", "small"):
                        client.patch("/api/config", json={"chat_model": model}).raise_for_status()
                        self.assertEqual(json.loads(path.read_text())["chat_model"], model)
                        self.assertEqual(client.get("/api/config").json()["chat_model"], model)
                    models = client.get("/api/activity").json()["models"]
                    self.assertEqual((models["chat"], models["pending_chat"]), ("local", "small"))
                    later = client.portal.call(submit, "chat")
                    decision = client.portal.call(submit, "decision")
                finally:
                    release.set()

                async def finish():
                    await asyncio.wait_for(asyncio.gather(active.future, waiting.future, later.future, decision.future), 5)

                client.portal.call(finish)
                self.assertEqual(used, [("local", "local"), ("small", "small"), ("small", "small"), ("small", "decision")])
                self.assertEqual(client.get("/api/activity").json()["models"]["chat"], "small")
                log = client.get(f"/api/calls/{waiting.key}").json()["log"]
                self.assertIn('"model": "small"', log)
                self.assertIn('"chat_model": "small"', log)
                client.patch("/api/config", json={"chat_model": "instant"}).raise_for_status()
                self.assertEqual(client.get("/api/activity").json()["models"]["chat"], "instant")
            with TestClient(create_app(root)) as client:
                self.assertEqual(client.get("/api/config").json()["chat_model"], "instant")

    def test_interval_overlap_and_cancelled_wait(self):
        row = dict(source="test", queued=85, started=100, ended=120, status="completed",
                   input_tokens=8, output_tokens=2)
        cancelled = dict(row, queued=105, started=None, ended=112.5, status="cancelled",
                         input_tokens=None, output_tokens=None)
        result = summarise([row, cancelled], 1000, 900, 90)
        self.assertEqual(result["load"][:2], [1, 0])
        self.assertEqual(result["waiting"][:2], [0.5, 0])
        self.assertEqual(result["demand"][0], 1.5)
        self.assertEqual(result["sources"][0]["seconds"], 15)
        self.assertAlmostEqual(result["today"]["utilisation"], 20 / 910)

    def test_polls_only_accumulate_in_the_current_clock_interval(self):
        row = dict(source="test", queued=3555, started=3585, ended=None, status="running",
                   input_tokens=None, output_tokens=None)
        early, late, rollover = [summarise([row], now, 3600, 0) for now in (3605, 3659.5, 3660)]
        self.assertEqual(early["start"], 60)
        self.assertEqual(early["start"], late["start"])
        self.assertEqual(early["waiting"][-2], 0.5)
        self.assertEqual(early["load"][-2], 0.25)
        self.assertAlmostEqual(early["load"][-1], 5 / 60)
        self.assertAlmostEqual(late["load"][-1], 59.5 / 60)
        for series in ("load", "waiting", "demand"):
            self.assertEqual(early[series][:-1], late[series][:-1])
            self.assertEqual(late[series][1:-1], rollover[series][:-2])
        self.assertEqual(rollover["load"][-2:], [1, 0])

    def test_research_metrics_are_idempotent_and_grouped_by_mode(self):
        with tempfile.TemporaryDirectory() as name, patch("KoreLLM.app.providers.infer", return_value={"response": "ok"}):
            root = Path(name)
            settings().save(root / "settings.json")
            with TestClient(create_app(root)) as client:
                for mode in ("research", "lookup"):
                    reply = client.post("/api/inference", json={"messages": [{"role": "user", "content": "hello"}]})
                    key = reply.json()["call_id"]
                    payload = dict(mode=mode, success=True, tools=3, tokens=150, seconds=4.5,
                                   searches=2, failed=0, empty=1, sources=2, covered=1, questions=2)
                    for _ in range(2):
                        client.post(f"/api/calls/{key}/research", json=payload).raise_for_status()
                rows = client.get("/api/activity").json()["research"]
                self.assertEqual(["lookup", "research"], [row["mode"] for row in rows])
                self.assertEqual([1, 1], [row["completed"] for row in rows])
                self.assertEqual(150, rows[0]["tokens"])
                self.assertEqual(404, client.post("/api/calls/9999/research", json=payload).status_code)
                self.assertEqual(422, client.post(f"/api/calls/{key}/research", json=dict(payload, text="unexpected")).status_code)

    def test_residency_tracks_provider_independently_of_defaults_and_inventory(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            settings().save(root / "settings.json")
            with TestClient(create_app(root)) as client, patch("KoreLLM.app.providers._json") as query:
                query.side_effect = [{"models": [{"model": "external:latest"}]}, {"models": []}, OSError("offline")]
                self.assertEqual(client.get("/api/models/resident").json(), {"resident": ["external:latest"]})
                self.assertEqual(client.get("/api/models/resident").json(), {"resident": []})
                self.assertEqual(client.get("/api/models/resident").status_code, 502)
                self.assertEqual([call.args[1] for call in query.call_args_list], ["/api/ps"] * 3)
                self.assertEqual(client.get("/api/config").json()["chat_model"], "local")

    def test_effective_config_hides_unavailable_decision_without_changing_settings(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            Settings(provider="openai", base_url="http://localhost:1234/v1",
                     chat_model="chat", decision_model="saved").save(root / "settings.json")
            with TestClient(create_app(root)) as client:
                self.assertEqual(client.get("/api/config?effective=true").json()["decision_model"], "")
                self.assertEqual(client.get("/api/config").json()["decision_model"], "saved")
                self.assertEqual(client.get("/api/models/resident").json(), {"resident": None})

    def test_stream_uses_persisted_local_configuration_and_reports_failure(self):
        def infer(config, payload, on_token):
            self.assertEqual(payload["model"], "local")
            on_token("hello")
            if payload["job"] == "fail":
                raise ValueError("invalid request")
            return {"response": "hello"}

        with tempfile.TemporaryDirectory() as name, patch("KoreLLM.app.providers.infer", infer):
            root = Path(name)
            settings().save(root / "settings.json")
            with TestClient(create_app(root)) as client:
                for bad in ("https://example.org", "http://user:pwd@localhost", "http://localhost:99999"):
                    self.assertEqual(client.patch("/api/config", json={"base_url": bad}).status_code, 422)
                client.patch("/api/config", json={"concurrency": 2}).raise_for_status()
                for job in ("ok", "fail"):
                    response = client.post("/api/inference", json={
                        "job": job, "stream": True, "include_log": True,
                        "messages": [{"role": "user", "content": "hi"}]})
                    token, final = map(json.loads, response.iter_lines())
                    self.assertEqual(token, {"token": "hello"})
                    self.assertIn("result" if job == "ok" else "error", final)
                    outcome = final.get("result", final)
                    log = client.get(f"/api/calls/{outcome['call_id']}").json()["log"]
                    self.assertEqual(outcome["call_log"], log)
                    self.assertIn("invalid request" if job == "fail" else "hello", log)
            with TestClient(create_app(root)) as client:
                self.assertEqual(client.get("/api/config").json()["concurrency"], 2)
                self.assertEqual(client.get("/api/activity").json()["failed"], 1)
