"""Regression coverage for immediate session slash commands."""
import json
import os
import queue
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(os.environ["KORESTACK_ROOT"])
APP_DIR = ROOT / "KoreAgent2" / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from input_layer.routes_sessions import register_session_routes  # noqa: E402


class SessionRoutes(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        events = []
        finished = threading.Event()
        kc_submit_prompt = Mock(return_value={"conversation_id": 1, "message_id": 1})
        self.conversation = Mock(return_value={"id": 1})
        self.turns = Mock(return_value=[])
        self.events = events
        self.finished = finished
        self.submit = kc_submit_prompt
        self.queues = {}
        register_session_routes(
            app,
            config_getter=lambda: SimpleNamespace(),
            validate_session_id=lambda _session_id: None,
            make_run_event_queue=lambda _run_id: object(),
            queue_run_event=lambda _queue, event, priority=False: events.append(event),
            finish_run_event_queue=lambda _run_id: finished.set(),
            handle_stoprun_immediate=Mock(),
            load_session=lambda _session_id: SimpleNamespace(clear=Mock()),
            save_session=Mock(),
            create_session_context=lambda **_kwargs: SimpleNamespace(clear=Mock()),
            clear_session_working_data=Mock(),
            push_log_line=Mock(),
            run_queues=self.queues,
            run_queues_lock=threading.Lock(),
            sse=lambda value: f"data: {json.dumps(value)}\n\n",
            delete_session_state=Mock(),
            kc_save_turn=Mock(),
            get_session_turns=self.turns,
            get_session_conversation=self.conversation,
            ensure_session_conversation=Mock(),
            kc_submit_prompt=kc_submit_prompt,
            kc_get_messages=Mock(return_value=[]),
            kc_set_session_name=Mock(),
            kc_clear_session_history=Mock(),
        )

        self.client = TestClient(app)

    def test_live_and_saved_replies_render_only_on_request(self):
        text = "* **First:** *item*\n* `second`\n\n<b>literal</b>"
        self.turns.return_value = [{"role": role, "content": text} for role in ("user", "assistant")]
        path = "/sessions/test-session/history"
        user, reply = self.client.get(path + "?render=true").json()["turns"]
        self.assertNotIn("markup", user)
        self.assertIn("<li><strong>First:</strong> <em>item</em></li>", reply["markup"])
        self.assertIn("&lt;b&gt;literal&lt;/b&gt;", reply["markup"])
        self.assertNotIn("markup", self.client.get(path).json()["turns"][1])
        self.queues["live"] = queue.Queue()
        self.queues["live"].put({"type": "response", "response": text})
        self.queues["live"].put(None)
        stream = self.client.get("/runs/live/stream?render=true")
        event = json.loads(stream.text.splitlines()[0].removeprefix("data: "))
        self.assertEqual(event["response"], text)
        self.assertEqual(event["markup"], reply["markup"])

    def test_slash_prompt_executes_without_korechat_queue_or_llm(self):
        response = self.client.post("/sessions/test-session/prompt", json={"prompt": "/version"})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.finished.wait(2))
        self.assertTrue(any(event and event.get("type") == "progress" for event in self.events))
        self.submit.assert_not_called()

    def test_returning_to_a_pending_chat_follows_it_until_the_reply_arrives(self):
        path = "/sessions/test-session/history"
        self.conversation.side_effect = [{"status": state} for state in ("waiting_agent", "agent_processing", "active")]
        self.turns.return_value = [{"role": "user", "content": "hi"}]
        first = self.client.get(path).json()
        self.assertEqual(first["status"], "waiting_agent")
        self.assertEqual(first["turns"], self.turns.return_value)
        self.conversation.assert_called_once_with("test-session", refresh=True)
        polling = path + "?wait_for_reply=true"
        self.assertEqual(self.client.get(polling).json(), {"session_id": "test-session", "status": "agent_processing"})
        self.turns.assert_called_once()
        self.turns.return_value.append({"role": "assistant", "content": "hello"})
        last = self.client.get(polling).json()
        self.assertEqual(last["status"], "active")
        self.assertEqual(last["turns"], self.turns.return_value)
        self.submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
