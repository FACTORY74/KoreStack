"""Exercise editor contracts without submitting prompts or running user graphs."""
import io
import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from KoreAgentNetwork.app import runtime, store
from KoreAgentNetwork.app.server import app


def graph():
    return store.validate_network({
        "id": "fixture", "edges": [], "trigger_model": 2,
        "nodes": [
            {"id": "start", "kind": "python", "code": "return"},
            {"id": "ask", "kind": "agent2", "config": {"prompt_template": "Read {path}"},
             "inputs": [{"name": "path"}], "outputs": [{"name": "response"}]},
        ],
    })


class EditorTests(unittest.TestCase):
    def test_bad_late_block_stops_earlier_work(self):
        network = graph()
        result = TestClient(app).post("/api/validate", json={"network": network}).json()
        self.assertFalse(result["ok"])
        self.assertEqual(result["issues"][0]["node_id"], "ask")
        with patch.object(runtime, "_execute_node") as execute:
            with self.assertRaisesRegex(ValueError, "path"):
                runtime.run_network(network, scheduled=True)
            execute.assert_not_called()

    def test_checks_include_broken_ports_syntax_and_unsupported_outputs(self):
        network = graph()
        network["nodes"][0]["code"] = "if:"
        network["nodes"][1]["outputs"].append({"name": "unknown"})
        client = TestClient(app)
        response = client.post("/api/validate", json={"network": network}).json()
        self.assertIn("Python line 1", response["issues"][0]["message"])
        self.assertIn("Unsupported output", response["issues"][-1]["message"])
        network["edges"].append(dict(source_node="start", source_port="absent",
                                     target_node="ask", target_port="path"))
        self.assertFalse(client.post("/api/validate", json={"network": network}).json()["ok"])

    def test_step_accepts_a_manual_value_without_changing_the_definition(self):
        client = TestClient(app)
        node   = graph()["nodes"][1]
        for value, expected in [(None, False), ("/draft", True)]:
            response = client.post("/api/validate-node", json={"node": node, "inputs": {"path": value}})
            self.assertEqual(response.json()["ok"], expected)
        self.assertNotIn("default", node["inputs"][0])

    def test_stream_errors_do_not_become_successful_replies(self):
        node = graph()["nodes"][1]
        with patch.object(runtime, "suite_services", return_value={"koreagent2": "http://fixture"}), \
             patch.object(runtime, "_post_service_json", side_effect=lambda _, path, *args: {
                 "session_id": path.split("/")[-2], "run_id": "task",
             }), patch.object(runtime.urllib.request, "urlopen") as stream:
            for event in ({"type": "error", "run_id": "task", "message": "Failed"},
                          {"type": "response", "run_id": "wrong", "response": "Unexpected"},
                          {"type": "done", "run_id": "task"}):
                stream.return_value = io.BytesIO(b"data: " + json.dumps(event).encode() + b"\\n")
                result = runtime.run_node(node, {"path": "/draft"})
                self.assertEqual(result["status"], "failed")
                self.assertNotIn("outputs", result)

    def test_agent_session_and_stream(self):
        sessions = []

        def service(request, timeout):
            self.assertGreater(timeout, 0)
            if isinstance(request, str):
                self.assertTrue(request.endswith("/api/runs/task/stream"))
                return io.BytesIO(b': keepalive\n\ndata: {"type":"response","run_id":"task","response":"ok"}\n\n'
                                  b'data: {"type":"done","run_id":"task"}\n\n')
            self.assertEqual(json.loads(request.data), {"prompt": "Read /draft", "agent_version": 2})
            session = request.full_url.split("/")[-2]
            sessions.append(session)
            return io.BytesIO(json.dumps(dict(session_id=session, run_id="task")).encode())

        node = graph()["nodes"][1]
        with patch.object(runtime, "suite_services", return_value={"koreagent2": "http://fixture"}), \
             patch.object(runtime.urllib.request, "urlopen", side_effect=service):
            for _ in range(2):
                result = runtime.run_node(node, {"path": "/draft"})
                self.assertEqual(result["outputs"]["response"], "ok")
                self.assertEqual(result["outputs"]["session_id"], sessions[-1])
                self.assertEqual(result["timeline"][0]["status"], "completed")
        self.assertEqual(len(set(sessions)), 2)

    def test_no_commands_or_blind_retries(self):
        node = graph()["nodes"][1]
        node["config"]["prompt_template"] = "{path}"
        with patch.object(runtime, "_post_service_json", side_effect=RuntimeError("Unavailable")) as post:
            result = runtime.run_node(node, {"path": " /stoprun"})
            self.assertEqual(result["status"], "failed")
            post.assert_not_called()
            result = runtime.run_node(node, {"path": "Read /draft"})
            self.assertEqual(result["timeline"][0]["error"], "Unavailable")
            post.assert_called_once()

    def test_repeated_exits_have_separate_timeline_rows(self):
        network = graph()
        network["triggers"] = [{"source_node": "start", "name": "again", "target_node": "ask"}]

        def execute(node, inputs, timeout, context):
            if node["id"] == "start":
                for value in ("first", "second"):
                    runtime.fire_trigger(context["token"], "again", {"path": value})
                return {"ok": True, "outputs": {}}
            return {"ok": True, "outputs": {"response": inputs["path"]}}

        with patch.object(runtime, "_execute_node", side_effect=execute):
            run = runtime.run_network(network)
        self.assertEqual([row["node_id"] for row in run["timeline"]], ["start", "ask", "ask"])
        self.assertTrue(all(row["status"] == "completed" for row in run["timeline"]))
        self.assertEqual(run["nodes"]["ask"]["outputs"]["response"], "second")
