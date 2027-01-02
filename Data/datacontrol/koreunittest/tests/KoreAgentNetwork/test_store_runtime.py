from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from KoreAgentNetwork.app import config, runtime, store
from KoreAgentNetwork.app.server import app


class KoreAgentNetworkTests(unittest.TestCase):
    def test_service_api_base_retains_proxy_prefix(self):
        urls = {"koreagent2": "http://host/agent/ui/", "korellm": "http://host/models"}
        with patch.object(config, "get_suite_urls_map", return_value=urls), patch.object(config, "load_suite_config", return_value={}):
            self.assertEqual(config.suite_services(), {"koreagent2": "http://host/agent", "korellm": "http://host/models"})

    def test_starter_reads_agent2_models(self):
        first, last = store.default_network()["nodes"]
        status = {"model": "writer", "system_one_model": "decision"}
        def get(service, path):
            self.assertEqual((service, path), ("koreagent2", "/status"))
            return status

        outputs = {}
        summary = {}
        exec(first["code"], {"api_get": get, "outputs": outputs})
        exec(last["code"], {"inputs": outputs, "outputs": summary})
        self.assertEqual(outputs["model"], "writer")
        self.assertEqual(summary["summary"], {"model": "writer", "system_one": "decision"})


    def test_live_progress_follows_nested_writer_and_clears_after_failure(self) -> None:
        network = store.validate_network(self._trigger_network())
        client = TestClient(app)
        url = f"/api/networks/{network['id']}/progress"

        def execute(node, inputs, timeout, context):
            token = context["token"]
            if node["id"] == "a":
                runtime.fire_trigger(token, "go", {})
                self.assertEqual(client.get(url).json()["node_id"], "a")
                raise ValueError("loop stopped")
            response = client.post("/api/internal/progress", json={"token": token, "message": "Article 12/30"})
            self.assertEqual(response.status_code, 200)
            progress = client.get(url).json()
            self.assertEqual(progress["node_id"], "b")
            self.assertEqual(progress["message"], "Article 12/30")
            self.assertNotIn("token", progress)
            return {"ok": True, "outputs": {"value": 1}}

        with patch.object(runtime, "_execute_node", side_effect=execute):
            result = runtime.run_node(network["nodes"][0], {}, network)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(client.get(url).json(), {"running": False})

    def test_long_loop_keeps_per_block_limit_after_first_hour(self) -> None:
        network = store.validate_network({**self._trigger_network(), "run_timeout_seconds": 21600})
        with patch.object(runtime.time, "monotonic", side_effect=[0, 4000, 21590]):
            session = runtime._new_session(network)
            self.assertEqual(runtime._flow_timeout(session), runtime.NODE_TIMEOUT_SECONDS)
            self.assertEqual(runtime._flow_timeout(session), 10)

    def test_network_rejects_invalid_run_timeout(self) -> None:
        for timeout in (0, True, "3600", 21601):
            with self.subTest(timeout=timeout), self.assertRaisesRegex(ValueError, "run_timeout_seconds"):
                store.validate_network({**self._trigger_network(), "run_timeout_seconds": timeout})

    def test_network_rejects_duplicate_input_connection(self) -> None:
        network = store.default_network()
        network["edges"].append({
            "id":          "edge_duplicate",
            "source_node": "agent_status",
            "source_port": "model",
            "target_node": "status_summary",
            "target_port": "status",
        })
        with self.assertRaisesRegex(ValueError, "more than one connection"):
            store.validate_network(network)

    def test_runtime_passes_output_to_named_input(self) -> None:
        network = {
            "id": "test_network",
            "nodes": [
                {"id": "source", "label": "Source", "position": {}, "inputs": [], "outputs": [{"name": "value"}], "code": "outputs['value'] = 4"},
                {"id": "target", "label": "Target", "position": {}, "inputs": [{"name": "value"}], "outputs": [{"name": "doubled"}], "code": "outputs['doubled'] = inputs['value'] * 2"},
            ],
            "edges": [{"id": "edge_value", "source_node": "source", "source_port": "value", "target_node": "target", "target_port": "value"}],
        }
        clean = store.validate_network(network)
        with patch.object(runtime, "suite_services", return_value={}):
            result = runtime.run_network(clean)
        self.assertTrue(result["ok"])
        self.assertEqual(result["order"], ["source", "target"])
        self.assertEqual(result["nodes"]["target"]["outputs"]["doubled"], 8)
        self.assertIn("inputs", result["nodes"]["target"])

    def test_runtime_rejects_cycles(self) -> None:
        network = {
            "id": "cycle_network",
            "nodes": [
                {"id": "one", "label": "One", "position": {}, "inputs": [{"name": "value"}], "outputs": [{"name": "value"}], "code": "outputs['value'] = inputs['value']"},
                {"id": "two", "label": "Two", "position": {}, "inputs": [{"name": "value"}], "outputs": [{"name": "value"}], "code": "outputs['value'] = inputs['value']"},
            ],
            "edges": [
                {"id": "edge_one", "source_node": "one", "source_port": "value", "target_node": "two", "target_port": "value"},
                {"id": "edge_two", "source_node": "two", "source_port": "value", "target_node": "one", "target_port": "value"},
            ],
        }
        clean = store.validate_network(network)
        with self.assertRaisesRegex(ValueError, "cycle"):
            runtime.run_network(clean)

    def test_network_api_creates_saves_and_runs_a_network(self) -> None:
        with TemporaryDirectory() as directory, patch.object(store, "NETWORKS_DIR", Path(directory)):
            client   = TestClient(app)
            created  = client.post("/api/networks", json={"title": "API network"})
            self.assertEqual(created.status_code, 200)
            network  = created.json()["network"]
            network["nodes"] = [{
                "id":       "constant",
                "label":    "Constant",
                "position": {"x": 0, "y": 0},
                "inputs":   [],
                "outputs":  [{"name": "answer"}],
                "code":     "outputs['answer'] = 42",
            }]
            network["edges"] = []
            saved = client.put(f"/api/networks/{network['id']}", json={"network": network})
            self.assertEqual(saved.status_code, 200)
            run = client.post(f"/api/networks/{network['id']}/run")
            self.assertEqual(run.status_code, 200)
            self.assertEqual(run.json()["run"]["nodes"]["constant"]["outputs"]["answer"], 42)

    def test_single_block_runs_with_custom_inputs(self) -> None:
        node = {"id": "n", "code": "outputs['out'] = inputs['x'] * 2", "inputs": [{"name": "x"}], "outputs": [{"name": "out"}]}
        ok = runtime.run_node(node, {"x": 21})
        self.assertEqual((ok["status"], ok["outputs"]["out"]), ("completed", 42))
        bad = runtime.run_node({**node, "code": "pass"}, {"x": 1})
        self.assertEqual(bad["status"], "failed")
        response = TestClient(app).post("/api/run-node", json={"node": node, "inputs": {"x": 5}})
        self.assertEqual(response.json()["result"]["outputs"]["out"], 10)

    def test_llm_block_renders_prompt_template(self) -> None:
        node = {
            "id": "ask",
            "kind": "llm",
            "config": {"prompt_template": "Summarise {topic}"},
            "inputs": [{"name": "topic"}],
            "outputs": [{"name": "response"}, {"name": "prompt"}, {"name": "model"}],
            "code": "",
        }
        with patch.object(runtime, "_call_llm", return_value={"response": "Done", "model": "chat-x", "prompt_tokens": 12, "completion_tokens": 5, "tokens_per_second": 20.0}) as llm:
            result = runtime.run_node(node, {"topic": "the outage"})
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["outputs"]["response"], "Done")
        self.assertEqual(result["outputs"]["prompt"], "Summarise the outage")
        self.assertEqual(result["outputs"]["model"], "chat-x")
        self.assertEqual(llm.call_args.args[:2], ("Summarise the outage", ""))

    def test_scheduled_inference_keeps_network_and_block_attribution(self) -> None:
        node = {"id": "ask", "kind": "llm", "label": "Editor", "config": {"prompt_template": "Summarise"},
                "inputs": [], "outputs": [{"name": "response"}], "code": ""}
        network = {"id": "daily", "title": "Daily News", "nodes": [node], "edges": [], "triggers": []}
        with patch.object(runtime, "_post_service_json", return_value={"response": "Done"}) as post:
            runtime.run_network(network, scheduled=True)
        service, path, body, timeout = post.call_args.args
        self.assertEqual((service, path), ("korellm", "/api/inference"))
        self.assertEqual((body["priority"], body["job"]), (3, "Daily News / Editor"))
        self.assertEqual(body["timeout"], 900)
        self.assertGreater(timeout, body["queue_timeout"] + body["timeout"])

    def test_judge_block_converts_probability_to_verdict(self) -> None:
        node = {
            "id": "judge",
            "kind": "judge",
            "config": {"question": "Does {response} answer {prompt}?", "threshold": 0.8},
            "inputs": [{"name": "prompt"}, {"name": "response"}],
            "outputs": [{"name": "verdict"}, {"name": "probability"}, {"name": "question"}],
            "code": "",
        }
        with patch.object(runtime, "_call_decision", return_value={"probability": 0.92, "model": "clef"}) as judge:
            result = runtime.run_node(node, {"prompt": "Capital of France?", "response": "Paris"})
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["outputs"]["verdict"], True)
        self.assertEqual(result["outputs"]["probability"], 0.92)
        self.assertEqual(result["outputs"]["question"], "Does Paris answer Capital of France??")
        self.assertEqual(judge.call_args.args[1], {"prompt": "Capital of France?", "response": "Paris"})

    def test_python_block_helpers_can_call_llm_and_judge(self) -> None:
        requests: list[dict] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                packet = body
                requests.append(packet)
                if packet.get("kind") == "decision":
                    payload = {"answers": {"verdict": {"noul": 0.85}}, "model": "clef", "prompt_tokens": 1, "completion_tokens": 1, "tokens_per_second": 0}
                else:
                    payload = {"response": "stubbed response", "model": "chat", "prompt_tokens": 2, "completion_tokens": 3, "tokens_per_second": 4}
                encoded = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, _format, *_args):  # noqa: A003
                return

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        node = {
            "id": "helpers",
            "kind": "python",
            "inputs": [{"name": "prompt"}, {"name": "response"}],
            "outputs": [{"name": "answer"}, {"name": "score"}, {"name": "default_score"}],
            "code": (
                "outputs['answer'] = llm(inputs['prompt'])\n"
                "outputs['score'] = judge('Does the response answer the prompt?', {'prompt': inputs['prompt'], 'response': inputs['response']})\n"
                "outputs['default_score'] = judge('Is the answer useful?')"
            ),
        }
        try:
            with patch.object(runtime, "suite_services", return_value={"korellm": f"http://127.0.0.1:{server.server_port}"}):
                result = runtime.run_node(node, {"prompt": "Say hello", "response": "Hello"})
        finally:
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["outputs"]["answer"], "stubbed response")
        self.assertEqual(result["outputs"]["score"], 0.85)
        self.assertEqual(result["outputs"]["default_score"], 0.85)
        default_judge_packet = next(
            packet for packet in requests
            if packet.get("kind") == "decision"
            and packet["questions"]["verdict"]["instructions"] == "Is the answer useful?"
        )
        self.assertEqual(default_judge_packet["state"], {})
        self.assertEqual(requests[0]["messages"][0]["content"], "Say hello")
        self.assertEqual(requests[0]["timeout"], 900)
        self.assertTrue(all(p["source"] == "KoreAgentNetwork" and p["priority"] == 2 for p in requests))

    def test_python_block_file_helpers_use_datauser_root(self) -> None:
        with TemporaryDirectory() as root:
            code = (
                "write_json('/idx.json', {'i': 2})\n"
                "outputs['data'] = read_json('idx.json')\n"
                "outputs['files'] = list_files('*.json')\n"
                "with open('sub/a.txt', 'w') as handle:\n"
                "    handle.write('hi')\n"
                "outputs['text'] = read_text('/sub/a.txt')\n"
                "outputs['rel'] = exists('sub/a.txt')\n"
            )
            node = {"id": "n", "kind": "python", "code": code, "inputs": [], "outputs": [{"name": n} for n in ("data", "files", "text", "rel")]}
            bad = {**node, "code": "read_text('../secret.txt')", "outputs": []}
            with patch("KoreAgentNetwork.app.runtime.get_datauser_root", return_value=Path(root)):
                result = runtime.run_node(node, {})
                escaped = runtime.run_node(bad, {})
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(result["outputs"], {"data": {"i": 2}, "files": ["idx.json"], "text": "hi", "rel": True})
            self.assertTrue((Path(root) / "sub" / "a.txt").exists())
            self.assertEqual(escaped["status"], "failed")
            self.assertIn("escapes", escaped["error"])


    def test_python_block_supports_early_return_and_novalue(self) -> None:
        code = (
            "outputs['result'] = NoValue\n"
            "if not exists('prompts.txt'):\n"
            "    return\n"
            "items = read_text('prompts.txt').splitlines()\n"
            "i = read_json('prompts.idx.json', default=0)\n"
            "outputs['result'] = items[i % len(items)]\n"
            "write_json('prompts.idx.json', (i + 1) % len(items))\n"
        )
        node = {"id": "n", "kind": "python", "code": code, "inputs": [], "outputs": [{"name": "result"}]}
        with TemporaryDirectory() as root, patch("KoreAgentNetwork.app.runtime.get_datauser_root", return_value=Path(root)):
            self.assertIsNone(runtime.run_node(node, {})["outputs"]["result"])
            (Path(root) / "prompts.txt").write_text("a\nb\n", encoding="utf-8")
            picked = [runtime.run_node(node, {})["outputs"]["result"] for _ in range(3)]
        self.assertEqual(picked, ["a", "b", "a"])

    @staticmethod
    def _trigger_network() -> dict:
        def block(node_id: str, inputs: list, code: str) -> dict:
            return {"id": node_id, "label": node_id, "position": {}, "inputs": inputs, "outputs": [{"name": "value"}], "code": code}
        return {
            "id": "trigger_network",
            "trigger_model": 2,
            "nodes": [
                block("a", [], "outputs['value'] = 1"),
                block("b", [{"name": "value", "default": 0}], "outputs['value'] = inputs['value'] + 1"),
                block("c", [{"name": "value", "default": 0}], "outputs['value'] = inputs['value']"),
            ],
            "edges": [{"id": "edge_bc", "source_node": "b", "source_port": "value", "target_node": "c", "target_port": "value"}],
            "triggers": [{"name": "go", "source_node": "a", "target_node": "b"}],
        }

    def test_network_runs_trigger_targets_without_explicit_trigger_calls(self) -> None:
        clean = store.validate_network(self._trigger_network())
        with patch.object(runtime, "suite_services", return_value={}):
            result = runtime.run_network(clean)
        self.assertEqual(result["order"], ["a", "b", "c"])
        self.assertEqual(result["nodes"]["b"]["outputs"]["value"], 1)
        self.assertEqual(result["nodes"]["c"]["outputs"]["value"], 1)

    def test_next_exit_runs_the_following_block_automatically(self) -> None:
        network = self._trigger_network()
        network["triggers"][0]["name"] = "next"
        with patch.object(runtime, "suite_services", return_value={}):
            result = runtime.run_network(store.validate_network(network))
        self.assertEqual(result["nodes"]["c"]["outputs"]["value"], 1)

    def test_manual_play_does_not_follow_next(self) -> None:
        network = self._trigger_network()
        network["triggers"][0]["name"] = "next"
        clean = store.validate_network(network)
        with patch.object(runtime, "suite_services", return_value={}):
            record = runtime.run_node(clean["nodes"][0], {}, clean, {})
        self.assertEqual(record["status"], "completed")
        self.assertNotIn("triggered", record)

    def test_old_triggers_become_next_or_named_exits(self) -> None:
        legacy = self._trigger_network()
        del legacy["trigger_model"]
        clean = store.validate_network(legacy)
        self.assertEqual(clean["triggers"][0]["name"], "next")
        legacy = self._trigger_network()
        del legacy["trigger_model"]
        legacy["nodes"][0]["code"] = "trigger('go')"
        clean = store.validate_network(legacy)
        self.assertEqual(clean["triggers"][0]["name"], "go")
        self.assertEqual(clean["nodes"][0]["exits"], ["go"])

    def test_next_is_one_to_one(self) -> None:
        network = self._trigger_network()
        network["triggers"] = [{"name": "next", "source_node": "a", "target_node": "c"}, {"name": "next", "source_node": "b", "target_node": "c"}]
        with self.assertRaisesRegex(ValueError, "only one block"):
            store.validate_network(network)

    def test_trigger_payload_rejects_unknown_inputs(self) -> None:
        clean = store.validate_network(self._trigger_network())
        session = runtime._new_session(clean)
        with self.assertRaisesRegex(ValueError, "no input named: typo"):
            runtime._run_flow(session, "b", {"typo": 1}, 5, [])

    def test_network_cannot_run_twice_at_once(self) -> None:
        runtime._acquire("busy_network")
        try:
            with self.assertRaises(runtime.NetworkBusy):
                runtime._acquire("busy_network")
        finally:
            runtime._release("busy_network")
        self.assertFalse(runtime.is_locked("busy_network"))

    def test_save_rejects_stale_base_and_leaves_no_temp_files(self) -> None:
        with TemporaryDirectory() as directory, patch.object(store, "NETWORKS_DIR", Path(directory)):
            first = store.save_network(store.default_network())
            with self.assertRaises(store.NetworkConflict):
                store.save_network(first, "1999-01-01T00:00:00+00:00")
            store.save_network(first, first["updated_at"])
            self.assertEqual([item.suffix for item in Path(directory).iterdir()], [".json"])


if __name__ == "__main__":    unittest.main()