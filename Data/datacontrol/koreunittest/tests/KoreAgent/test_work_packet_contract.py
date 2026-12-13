import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

KORESTACK_ROOT = Path(os.environ["KORESTACK_ROOT"])
KOREAGENT_APP = str(KORESTACK_ROOT / "KoreAgent" / "app")
if KOREAGENT_APP not in sys.path:
    sys.path.insert(0, KOREAGENT_APP)

from api.routes_work_packet import register_work_packet_routes


class WorkPacketContractTests(unittest.TestCase):
    def test_chat_response_has_stable_typed_fields(self) -> None:
        app = FastAPI()
        register_work_packet_routes(
            app,
            call_llm_chat=lambda **_kwargs: SimpleNamespace(
                response="answer",
                finish_reason="stop",
                prompt_tokens=12,
                completion_tokens=3,
                tokens_per_second=4.5,
            ),
            get_active_model=lambda: "local-model",
            get_active_num_ctx=lambda: 2048,
        )

        response = TestClient(app).post(
            "/api/work-packet",
            json={"json_text": json.dumps({"prompt": "question"})},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "response": "answer",
                "model": "local-model",
                "finish_reason": "stop",
                "prompt_tokens": 12,
                "completion_tokens": 3,
                "tokens_per_second": 4.5,
            },
        )


if __name__ == "__main__":
    unittest.main()
