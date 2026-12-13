"""Regression coverage for immediate session slash commands."""
import os
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(os.environ["KORESTACK_ROOT"])
APP_DIR = ROOT / "KoreAgent" / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from input_layer.routes_sessions import register_session_routes  # noqa: E402


class SessionRoutes(unittest.TestCase):
    def test_slash_prompt_executes_without_korechat_queue_or_llm(self):
        app = FastAPI()
        events = []
        finished = threading.Event()
        kc_submit_prompt = Mock(return_value={"conversation_id": 1, "message_id": 1})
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
            run_queues={},
            run_queues_lock=threading.Lock(),
            sse=lambda value: value,
            delete_session_state=Mock(),
            kc_save_turn=Mock(),
            get_session_turns=lambda _session_id: [],
            get_session_conversation=lambda _session_id: {"id": 1},
            ensure_session_conversation=Mock(),
            kc_submit_prompt=kc_submit_prompt,
            kc_get_messages=Mock(return_value=[]),
            kc_set_session_name=Mock(),
            kc_clear_session_history=Mock(),
        )

        response = TestClient(app).post("/sessions/test-session/prompt", json={"prompt": "/version"})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(finished.wait(2))
        self.assertTrue(any(event and event.get("type") == "progress" for event in events))
        kc_submit_prompt.assert_not_called()


if __name__ == "__main__":
    unittest.main()
