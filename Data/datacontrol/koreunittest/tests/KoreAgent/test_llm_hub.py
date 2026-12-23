"""Exercise the hosted transport without contacting the suite or a model."""
import io
import json
import os
import sys
import unittest
import urllib.error
from contextvars import Context
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient


APP_ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent" / "app"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import llm_client as client
import llm_hub as hub
from agent.tool_runtime.loop import run_tool_loop
from api.routes_work_packet import register_work_packet_routes
from input_layer.routes_status import register_status_routes
from utils.runtime_logger import SessionLogger


def response(*events):
    return io.BytesIO(b"\n".join(json.dumps(event).encode() for event in events))


class HubTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, KOREAGENT_STANDALONE="0"))
        self.enterContext(patch.object(hub, "_url", ""))
        for name in ("_active_host", "_active_model", "_active_system_one_model", "_active_num_ctx"):
            self.enterContext(patch.object(hub.core, name, getattr(hub.core, name)))
        self.http = self.enterContext(patch("urllib.request.urlopen"))
        self.log = self.enterContext(patch.object(hub.core, "_llm_call_log_fn", Mock()))
        with patch.object(hub, "get_suite_urls_map", return_value={"korellm": "http://hub:29619/ui"}):
            hub.configure("http://unused:11434")

    def test_stream_forwards_tool_messages_and_preserves_job(self):
        tokens = []
        tools = [{"type": "function", "function": {"name": "count"}}]
        message = {"role": "assistant", "tool_calls": [{"function": {"name": "count", "arguments": "{}"}}]}
        self.http.return_value = response({"token": "hi"}, {"result": {
            "call_id": 12, "call_log": "stream\nreport",
            "model": "actual", "message": message, "finish_reason": "tool_calls", "prompt_tokens": 12}})
        with hub.origin(*hub.job_origin({"kind": "persistent", "name": "persistent_task-1"})):
            result = client.call_llm_chat("ignored", [message], tools, num_ctx=512, timeout=20, on_token=tokens.append)
        request = self.http.call_args.args[0]
        self.assertEqual(request.full_url, "http://hub:29619/api/inference")
        self.assertGreater(self.http.call_args.kwargs["timeout"], 920)
        data = json.loads(request.data)
        self.assertIs(data["include_log"], True)
        self.assertEqual(result.call_id, 12)
        self.log.assert_called_once_with("stream\nreport")
        self.assertNotIn("model", data)
        self.assertNotIn("num_predict", data["options"])
        self.assertEqual((data["source"], data["job"], data["priority"]), ("Persistent", "task-1", 4))
        self.assertEqual((data["timeout"], data["queue_timeout"], data["stream"]), (20, 900, True))
        self.assertEqual((data["tools"], data["messages"], data["options"]["num_ctx"]), (tools, [message], 512))
        self.assertEqual((tokens, result.tool_calls, result.prompt_tokens), (["hi"], message["tool_calls"], 12))

    def test_reports_go_to_current_run_only_and_leave_round_notes(self):
        root = Path(f"agent-log-test-{uuid4().hex}")
        service, run = root / "service.txt", root / "run.txt"
        self.addCleanup(root.rmdir)
        for path in (service, run):
            self.addCleanup(path.unlink, missing_ok=True)
        report = "hosted thinking\nhosted answer"
        self.http.side_effect = [
            response(dict(call_id=1, call_log="outside run", response="ok")),
            response(dict(call_id=2, call_log=report, model="chat",
                          message=dict(thinking="hosted thinking", content="hosted answer"))),
        ]
        with SessionLogger(service) as default:
            client.register_llm_call_logger(default.log_to_current_session)
            with SessionLogger(run) as logger:
                result = Context().run(hub.infer, "generate", prompt="test")
                self.assertEqual(result, {"call_id": 1, "response": "ok"})
                answer, *_ = run_tool_loop(
                    config=SimpleNamespace(resolved_model="chat", max_iterations=2, num_ctx=8192, skills_payload={}),
                    messages=[{"role": "user", "content": "hi"}], context_map=[], user_prompt="hi",
                    tool_defs=[], catalog_gates={}, active_tool_names=set(), logger=logger, quiet=True,
                    call_llm_chat=client.call_llm_chat, stop_requested=lambda: False, clear_stop=lambda: None,
                )
            client.log_to_session("after run")
        self.assertEqual(answer, "hosted answer")
        self.assertNotIn("timeout", json.loads(self.http.call_args.args[0].data))
        self.assertEqual(service.read_text(encoding="utf-8"), "outside run\nafter run\n")
        text = run.read_text(encoding="utf-8")
        self.assertIn("TOOL ROUND 1", text)
        self.assertIn(report, text)
        self.assertEqual((text.count("hosted thinking"), text.count("hosted answer")), (1, 1))

    def test_failures_log_once_without_exposing_report_in_exception(self):
        failure = dict(call_id=7, call_log="private\nreport", error="failed", detail="failed")
        self.http.side_effect = [
            response(failure), response({"token": "partial"}, failure),
            urllib.error.HTTPError("http://hub", 502, "upstream", {}, response(failure)),
            urllib.error.HTTPError("http://hub", 503, "offline", {}, io.BytesIO(b"offline")),
        ]
        for callback, message in [(None, "failed"), (str, "failed"), (None, "502.*failed")]:
            with self.assertRaisesRegex(RuntimeError, message) as caught:
                hub.infer("chat", on_token=callback)
            self.assertNotIn("private", str(caught.exception))
            self.log.assert_called_once_with(failure["call_log"])
            self.log.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "503.*offline"):
            hub.infer("chat")
        self.log.assert_not_called()

    def test_generate_and_transport_errors_never_retry_directly(self):
        self.http.side_effect = [
            response({"response": "ok", "prompt_tokens": 3, "completion_tokens": 4, "eval_duration_ns": 500000000}),
            OSError("offline"), response({"error": "failed"}), response({"token": "partial"}),
        ]
        result = client.call_ollama_extended("ignored", "generate")
        self.assertEqual((result.response, result.total_tokens, result.tokens_per_second), ("ok", 7, 8))
        data = json.loads(self.http.call_args.args[0].data)
        self.assertIs(data["include_log"], True)
        self.assertEqual((data["kind"], data["source"], data["priority"]), ("generate", "KoreAgent", 1))
        for message, callback in (("offline", None), ("failed", str), ("without a result", str)):
            with self.assertRaisesRegex(RuntimeError, message):
                client.call_llm_chat("ignored", [], on_token=callback)
        self.assertEqual(self.http.call_count, 4)
        for call in self.http.call_args_list:
            self.assertEqual(call.args[0].full_url, "http://hub:29619/api/inference")

    def test_work_packets_use_hub_models_and_priority(self):
        app = FastAPI()
        register_work_packet_routes(app, call_llm_chat=client.call_llm_chat, call_system_one=client.call_system_one,
                                    get_active_num_ctx=lambda: 512, get_active_model=lambda: "cached",
                                    get_active_system_one_model=lambda: "cached-decision")
        self.http.side_effect = [
            response({"model": "chat", "message": {"content": "reply"}}),
            response({"model": "decision", "answers": {"ready": True}, "prompt_tokens": 5}),
        ]
        decision = {"route": "system_one", "state": {"a": 1}, "images": ["abc"],
                    "questions": {"ready": {"type": "noul", "instructions": "Ready?"}}}
        with TestClient(app) as api:
            for kind, packet in (("chat", {"prompt": "hello"}), ("decision", decision)):
                reply = api.post("/api/work-packet", json={"json_text": json.dumps(packet)})
                self.assertEqual(reply.status_code, 200, reply.text)
                self.assertEqual(reply.json()["model"], kind)
                data = json.loads(self.http.call_args.args[0].data)
                self.assertNotIn("model", data)
                self.assertEqual((data["kind"], data["source"], data["priority"]), (kind, "Work packet", 2))
        self.assertEqual((data["images"], data["state"], reply.json()["prompt_tokens"]), (["abc"], {"a": 1}, 5))

    def test_model_selection_follows_hub_without_writing_settings(self):
        config = SimpleNamespace(num_ctx=512)
        initial = {"chat_model": "one", "decision_model": "a"}
        self.http.side_effect = [
            response(initial),
            response({"chat_model": "two", "decision_model": "b"}),
        ]
        hub.sync_config(config)
        self.assertEqual((config.resolved_model, config.system_one_model), ("one", "a"))
        hub.sync_config(config)
        self.assertEqual((client.get_active_model(), client.get_active_system_one_model()), ("two", "b"))
        requests = [call.args[0] for call in self.http.call_args_list]
        self.assertEqual([r.get_method() for r in requests], ["GET", "GET"])

    def test_explicit_preload_skips_resident_models(self):
        self.http.side_effect = [
            response({"resident": ["one"]}), response({"resident": ["a"]}),
            response({"resident": ["a"]}), response({"ok": True}),
        ]
        client.preload_ollama_model("one", num_ctx=8192)
        client.preload_system_one_model("a")
        client.preload_ollama_model("two", num_ctx=512)
        posts = [call.args[0] for call in self.http.call_args_list if call.args[0].get_method() == "POST"]
        self.assertEqual([req.full_url for req in posts], ["http://hub:29619/api/models/preload"])
        self.assertEqual(json.loads(posts[0].data)["model"], "two")

    def test_management_status_keeps_provider_when_stopped_and_supports_chat_only(self):
        app = FastAPI()
        register_status_routes(
            app, get_active_host=client.get_active_host, get_active_model=client.get_active_model,
            get_active_system_one_model=client.get_active_system_one_model,
            get_active_num_ctx=client.get_active_num_ctx, get_active_max_predict=client.get_active_max_predict,
            get_ollama_sampling_config=client.get_ollama_sampling_config,
            get_ollama_offload_mode=client.get_ollama_offload_mode,
            is_llm_running=client.is_llm_running, get_sandbox_enabled=bool, get_web_skills_enabled=bool,
            get_ollama_ps_rows=client.get_ollama_ps_rows, get_startup_state=dict, get_version_text=str,
        )
        settings = dict(provider="ollama", base_url="http://localhost:11434", chat_model="chat", decision_model="a")
        chat_only = dict(provider="openai", base_url="http://localhost:1234/v1", chat_model="other", decision_model="")
        self.http.side_effect = [
            response(settings), response({"resident": ["a"]}), response(settings), OSError("stopped"),
            response(chat_only), response(chat_only), response({"resident": []}),
        ]
        with TestClient(app) as api:
            active = api.get("/api/status/ollama").json()
            self.assertEqual((active["host"], active["backend"], active["rows"]),
                             (settings["base_url"], "ollama", [{"name": "a"}]))
            stopped = api.get("/api/status/ollama").json()
            self.assertEqual((stopped["host"], stopped["llm_running"]), (settings["base_url"], False))
            hub.sync_config(SimpleNamespace())
            self.assertEqual((client.get_active_model(), client.get_active_system_one_model()), ("other", ""))
            status = api.get("/api/status/ollama").json()
            self.assertEqual((status["host"], status["backend"], status["system_one_model"]),
                             (chat_only["base_url"], "openai", ""))
