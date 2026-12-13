import os
import sys
import unittest
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

KORESTACK_APP = str(Path(os.environ["KORESTACK_ROOT"]) / "KoreStack")
if KORESTACK_APP not in sys.path:
    sys.path.insert(0, KORESTACK_APP)

from KoreCommon.service_app import register_endpoint_manifest


class _EchoRequest(BaseModel):
    value: str


class ServiceContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        register_endpoint_manifest(
            self.app,
            service_key="contract-test",
            service_label="Contract test",
        )

        @self.app.get("/missing")
        def missing() -> dict:
            raise HTTPException(status_code=404, detail="Item not found")

        @self.app.post("/echo")
        def echo(body: _EchoRequest) -> dict:
            return {"value": body.value}

        self.client = TestClient(self.app)

    def test_http_errors_use_structured_envelope_and_openapi_schema(self) -> None:
        response = self.client.get("/missing")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(),
            {"error": {"code": "not_found", "message": "Item not found"}},
        )

        openapi = self.client.get("/openapi.json").json()
        self.assertEqual(openapi["info"]["version"], "unversioned")
        error_schema = openapi["paths"]["/missing"]["get"]["responses"]["default"]
        self.assertEqual(
            error_schema["content"]["application/json"]["schema"]["$ref"],
            "#/components/schemas/ServiceError",
        )
        self.assertIn("ServiceErrorDetail", openapi["components"]["schemas"])

    def test_request_validation_errors_have_safe_structured_details(self) -> None:
        response = self.client.post("/echo", json={"value": 123})
        payload = response.json()

        self.assertEqual(response.status_code, 422)
        self.assertEqual(payload["error"]["code"], "invalid_request")
        self.assertEqual(payload["error"]["message"], "Request validation failed")
        self.assertTrue(payload["error"]["details"])
        self.assertNotIn("input", payload["error"]["details"][0])


if __name__ == "__main__":
    unittest.main()
