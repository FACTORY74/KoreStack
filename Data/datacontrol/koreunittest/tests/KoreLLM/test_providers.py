"""Provider contract tests with an isolated loopback server."""

import json
import os
import sys
import threading
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


ROOT = Path(os.environ.get("KORESTACK_ROOT", Path(__file__).resolve().parents[5]))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from KoreLLM.app import providers
from KoreLLM.app.config import Settings
from KoreLLM.app.server import create_app
from fastapi.testclient import TestClient


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.replies = []
        requests, replies = self.requests, self.replies

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                requests.append((self.path, json.loads(data) if data else None))
                if not replies:
                    self.send_error(500)
                    return
                reply = replies.pop(0)
                if reply == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "/redirect-target")
                else:
                    self.send_response(200)
                self.end_headers()
                if callable(reply):
                    reply(self.wfile)
                    return
                self.wfile.write(reply if isinstance(reply, bytes) else json.dumps(reply).encode())

            do_POST = do_GET

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.config = {"provider": "ollama", "base_url": f"http://127.0.0.1:{server.server_port}",
                       "chat_model": "chat", "decision_model": "decision"}
        self.chat = {"kind": "chat", "model": "chat", "messages": [{"role": "user", "content": "Hi"}]}
        self.decision = {"kind": "decision", "model": "decision", "state": {"a": 2},
                         "questions": {"ready": {"type": "noul", "instructions": "Ready?"}}, "images": ["YQ=="]}

    def test_generation_limits_and_thinking_progress(self):
        chunks = [{"message": {"thinking": "working " * 5000}},
                  {"message": {"content": "ready"}, "done": True, "eval_count": 5001, "done_reason": "stop"}]
        self.replies.extend([b"\n".join(json.dumps(c).encode() for c in chunks),
                             {"done": True, "response": "ready"}, {"done": True, "response": "short"}])
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            Settings(**self.config).save(root / "settings.json")
            with TestClient(create_app(root)) as client:
                result = client.post("/api/inference", json=self.chat).json()
                self.assertEqual(result["response"], "ready")
                self.assertEqual(result["completion_tokens"], 5001)
                self.assertEqual(self.requests[-1][1]["options"]["num_predict"], 131072)
                log = client.get(f"/api/calls/{result['call_id']}").json()["log"]
                self.assertIn('"timeout": 900', log)
                client.patch("/api/config", json={"max_output_tokens": 32768, "generation_timeout": 480}).raise_for_status()
                for invalid in ({"max_output_tokens": 131073}, {"generation_timeout": 901}):
                    self.assertEqual(client.patch("/api/config", json=invalid).status_code, 422)
            with TestClient(create_app(root)) as client:
                for limit, deadline, actual, duration in [(64000, 900, 32768, 480), (64, 25, 64, 25)]:
                    result = client.post("/api/inference", json={
                        "kind": "generate", "prompt": "generate", "timeout": deadline,
                        "options": {"max_tokens": limit}}).json()
                    self.assertEqual(self.requests[-1][1]["options"]["num_predict"], actual)
                    log = client.get(f"/api/calls/{result['call_id']}").json()["log"]
                    self.assertIn(f'"timeout": {duration}', log)

    def test_busy_stream_cannot_reset_hard_deadline(self):
        def busy(output):
            try:
                for _ in range(100):
                    output.write(b'{"message":{"thinking":"working"}}\n')
                    time.sleep(0.02)
            except OSError:
                return

        self.replies.append(busy)
        start = time.monotonic()
        with self.assertRaisesRegex(TimeoutError, "time limit"):
            providers.infer(self.config, dict(self.chat, timeout=0.25))
        self.assertLess(time.monotonic() - start, 1.5)

    def test_hub_preserves_empty_completion_evidence_before_validation(self):
        self.replies.append({"message": {"content": "", "thinking": "unfinished"},
                             "done": True, "done_reason": "length", "prompt_eval_count": 54,
                             "eval_count": 4096, "eval_duration": 128_000_000_000})
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            Settings(**self.config).save(root / "settings.json")
            with TestClient(create_app(root)) as client:
                response = client.post("/api/inference", json=dict(
                    self.chat, include_log=True, job="Story writer", options={"num_predict": 4096}))
                self.assertEqual(response.status_code, 502)
                failure = response.json()
                self.assertIn("Missing provider response content", failure["call_log"])
                snapshot = client.get("/api/activity").json()
                self.assertEqual(snapshot["tokens"], 4150)
                self.assertNotIn("unfinished", str(snapshot))
            with TestClient(create_app(root)) as client:
                detail = client.get(f"/api/calls/{failure['call_id']}")
                self.assertEqual(detail.headers["cache-control"], "no-store")
                log = detail.json()["log"]
                self.assertEqual(log, failure["call_log"])
                for expected in ("Story writer", "ollama", "/api/chat", "Hi", "num_predict", "4096",
                                 "unfinished", "length", "Tokens/s: 32.00"):
                    self.assertIn(expected, log)
                self.assertEqual(client.get("/api/calls/999").status_code, 404)

    def test_log_separates_callers_and_preserves_partial_stream_and_decision(self):
        self.replies.extend([b'{"message":{"content":"partial"}}\nnot-json\n',
                             {"answers": {"ready": {"noul": 0.9}}, "usage": {"input_tokens": 2, "output_tokens": 1}}])
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            Settings(**self.config).save(root / "settings.json")
            with TestClient(create_app(root)) as client:
                stream = client.post("/api/inference", json=dict(self.chat, stream=True))
                final = json.loads(list(stream.iter_lines())[-1])
                self.assertNotIn("call_log", final)
                log = client.get(f"/api/calls/{final['call_id']}").json()["log"]
                for expected in ("partial", "not-json", "Invalid provider JSON"):
                    self.assertIn(expected, log)
                decision = client.post("/api/inference", json=self.decision).json()
                self.assertNotIn("call_log", decision)
                log = client.get(f"/api/calls/{decision['call_id']}").json()["log"]
                for expected in ("Ready?", "/v1/systemone", "YQ==", "0.9"):
                    self.assertIn(expected, log)
                self.assertNotIn("partial", log)

    def test_ollama_stream_tool_history_images_and_usage(self):
        call = {"id": "old", "type": "function", "function": {"name": "foo", "arguments": '{"x":1}'}}
        messages = [{"role": "user", "content": [{"type": "text", "text": "Hi"},
                     {"type": "image_url", "image_url": {"url": "data:image/png;base64,YQ=="}}]},
                    {"role": "assistant", "tool_calls": [call], "content": ""},
                    {"role": "tool", "tool_call_id": "old", "name": "foo", "content": "ok"}]
        chunks = [{"message": {"thinking": "private", "content": "Hello"}},
                  {"message": {"content": "!", "tool_calls": [{"function": {"name": "foo", "arguments": {"x": 2}}}]}},
                  {"done": True, "eval_count": 6, "prompt_eval_count": 10, "eval_duration": 500000000,
                   "prompt_eval_duration": 50}]
        self.replies.append(b"\n".join(json.dumps(chunk).encode() for chunk in chunks))
        tokens = []
        request = dict(self.chat, messages=messages, tools=[{"type": "function"}], options={"num_ctx": 1024})
        result = providers.infer(self.config, request, tokens.append)
        path, payload = self.requests[0]
        self.assertEqual(path, "/api/chat")
        self.assertEqual(payload["messages"][0], {"role": "user", "content": "Hi", "images": ["YQ=="]})
        self.assertEqual(payload["messages"][1]["tool_calls"][0]["function"]["arguments"], {"x": 1})
        self.assertEqual(payload["messages"][2], {"role": "tool", "tool_name": "foo", "content": "ok"})
        self.assertEqual(payload["tools"], request["tools"])
        self.assertEqual(payload["options"], request["options"])
        self.assertEqual(tokens, ["Hello", "!"])
        self.assertEqual(result["message"]["thinking"], "private")
        self.assertEqual(result["finish_reason"], "tool_calls")
        tool = result["message"]["tool_calls"][0]
        self.assertEqual(tool["id"], "ollama-0")
        self.assertEqual(json.loads(tool["function"]["arguments"]), {"x": 2})
        self.assertEqual((result["prompt_tokens"], result["completion_tokens"], result["tokens_per_second"]),
                         (10, 6, 12))
        self.assertEqual(result["prompt_eval_duration_ns"], 50)

    def test_openai_sse_reassembles_fragmented_tool_calls_and_usage(self):
        self.config.update(provider="openai", base_url=self.config["base_url"] + "/v1/")
        first = {"index": 0, "id": "a", "function": {"name": "foo", "arguments": '{"x":'}}
        second = {"index": 0, "function": {"arguments": "2}"}}
        events = [{"choices": [{"delta": {"content": "Hi", "tool_calls": [first]}}]},
                  {"choices": [{"delta": {"tool_calls": [second]}, "finish_reason": "tool_calls"}]},
                  {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 4}}]
        self.replies.append(("".join(f"data: {json.dumps(event)}\n\n" for event in events) + "data: [DONE]\n").encode())
        tokens = []
        self.chat.update(options={"num_predict": 123, "num_ctx": 456, "temperature": 0})
        result = providers.infer(self.config, self.chat, tokens.append)
        path, payload = self.requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(payload["max_tokens"], 123)
        self.assertEqual(payload["temperature"], 0)
        self.assertNotIn("num_ctx", payload)
        self.assertEqual(tokens, ["Hi"])
        self.assertEqual(result["message"]["tool_calls"], [
            {"type": "function", "id": "a", "function": {"name": "foo", "arguments": '{"x":2}'}}])
        self.assertEqual((result["prompt_tokens"], result["completion_tokens"]), (3, 4))

    def test_structured_outputs(self):
        schema = {"type": "object", "properties": {"text": {"type": "string"}}}
        for fmt in (schema, "json"):
            self.chat["format"] = fmt
            message = {"content": '{"text":"hi"}'}
            self.replies.extend([{"done": True, "message": message},
                                 {"choices": [{"message": message, "finish_reason": "stop"}]}])
            self.assertEqual(providers.infer(self.config, self.chat)["response"], message["content"])
            self.assertEqual(self.requests[-1][1]["format"], fmt)
            result = providers.infer(dict(self.config, provider="openai"), self.chat)
            self.assertEqual(result["response"], message["content"])
            response_format = self.requests[-1][1]["response_format"]
            if fmt == "json":
                self.assertEqual(response_format, {"type": "json_object"})
            else:
                self.assertEqual(response_format["json_schema"]["schema"], schema)

    def test_generation(self):
        request = {"kind": "generate", "model": "chat", "prompt": "Hi", "keep_alive": 0}
        self.replies.extend([{"response": "Hi!", "done": True, "done_reason": "length"},
                             {"choices": [{"message": {"content": "Hi!"}, "finish_reason": "stop"}]}])
        self.assertEqual(providers.infer(self.config, request)["finish_reason"], "length")
        self.assertEqual(self.requests[0][0], "/api/generate")
        self.assertEqual(self.requests[0][1]["keep_alive"], 0)
        result = providers.infer(dict(self.config, provider="openai"), request)
        self.assertEqual(result["response"], "Hi!")
        self.assertEqual(self.requests[1][1]["messages"], self.chat["messages"])

    def test_decision_and_warmup(self):
        reply = {"answers": {"ready": {"type": "noul", "noul": 0.9}}, "usage": {"input_tokens": 2, "output_tokens": 1}}
        self.replies.extend([reply, reply])
        result = providers.infer(self.config, self.decision)
        self.assertEqual(result["answers"], reply["answers"])
        self.assertEqual((result["prompt_tokens"], result["completion_tokens"]), (2, 1))
        self.assertEqual(self.requests[0][1]["images"], ["YQ=="])
        providers.preload(self.config, "decision", {})
        self.assertEqual([path for path, _ in self.requests], ["/v1/systemone"] * 2)

    def test_management(self):
        self.replies.extend([{"models": [{"model": "chat"}]}, {"models": [{"name": "chat"}]},
                             {"done": True}, {"done": True}, {"data": [{"id": "other"}]}])
        self.assertEqual(providers.list_models(self.config), ["chat"])
        self.assertEqual(providers.resident_models(self.config), ["chat"])
        providers.preload(self.config, "chat", {"num_ctx": 8192})
        providers.unload(self.config, "chat")
        self.config["provider"] = "openai"
        self.assertEqual(providers.list_models(self.config), ["other"])
        self.assertEqual([path for path, _ in self.requests],
                         ["/api/tags", "/api/ps", "/api/generate", "/api/generate", "/v1/models"])
        self.assertEqual(self.requests[2][1]["keep_alive"], -1)
        self.assertEqual(self.requests[3][1]["keep_alive"], 0)
        self.assertRaises(NotImplementedError, providers.resident_models, self.config)
        self.assertRaises(NotImplementedError, providers.preload, self.config, "chat", {})
        self.assertRaises(NotImplementedError, providers.unload, self.config, "chat")
        self.assertRaises(NotImplementedError, providers.infer, self.config, self.decision)

    def test_reject_malformed_and_partial_responses(self):
        for provider, request, reply, callback in (
            ("ollama", self.chat, {"done": True}, None),
            ("ollama", self.chat, {"message": {"content": "incomplete"}}, None),
            ("ollama", self.chat, {"done": True, "message": {"tool_calls": [{}]}}, None),
            ("ollama", self.chat, {"message": {"content": "partial"}}, str),
            ("ollama", self.decision, {"answers": {}}, None),
            ("openai", self.chat, {"choices": []}, None),
            ("openai", self.chat, b'data: {"choices":[{"delta":{"content":"partial"}}]}\n', str),
            ("openai", self.chat, {"error": {"message": "failed"}}, None),
            ("openai", self.chat, b"invalid", None),
        ):
            with self.subTest(reply=reply), self.assertRaises(RuntimeError):
                self.replies.append(reply)
                providers.infer(dict(self.config, provider=provider), request, callback)

    def test_redirect_is_not_followed(self):
        self.replies.append("redirect")
        with self.assertRaisesRegex(RuntimeError, "302"):
            providers.list_models(self.config)
        self.assertEqual(self.requests, [("/api/tags", None)])
