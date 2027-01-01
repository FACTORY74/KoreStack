import urllib.error
import unittest
from email.message import Message
from unittest.mock import patch

from fastapi.testclient import TestClient

from KoreLiveWeb.app import server
from KoreLiveWeb.app import web_fetch


class WebFetchResultTests(unittest.TestCase):
    def test_directory_preserves_repeated_status_labels_with_their_titles(self):
        html = "<main>" + "".join(
            f'<div><a href="/{i}"><h2>Clinic {i}</h2><span>{status}</span></a></div>'
            for i, status in enumerate(["Open", "Closed", "Open"])) + "</main>"
        with patch.object(web_fetch, "_fetch_html", return_value=(html, "https://example.org/")):
            result = web_fetch.fetch_page_text("https://example.org/")
        self.assertIn("Clinic 0 | Open\nClinic 1 | Closed\nClinic 2 | Open", result["content"])

    def assert_error(self, result, code):
        if result["status"] != "error":
            self.fail(f"Expected an error result, got {result}")
        self.assertEqual(result["error"]["code"], code)

    def test_empty_url_returns_typed_validation_error(self):
        result = web_fetch.fetch_page_text("")

        self.assert_error(result, "invalid_url")

    def test_unsupported_scheme_returns_typed_validation_error(self):
        result = web_fetch.fetch_page_text("ftp://example.com/article")

        self.assert_error(result, "unsupported_scheme")

    def test_http_failure_returns_typed_error(self):
        failure = urllib.error.HTTPError("https://example.com", 503, "Unavailable", Message(), None)
        with patch.object(web_fetch, "_fetch_html", side_effect=failure):
            result = web_fetch.fetch_page_text("https://example.com")

        self.assert_error(result, "http_error")
        if result["status"] != "error":
            self.fail(f"Expected an error result, got {result}")
        self.assertEqual(result["error"]["message"], "HTTP 503")

    def test_network_failure_returns_typed_error(self):
        with patch.object(web_fetch, "_fetch_html", side_effect=urllib.error.URLError("timed out")):
            result = web_fetch.fetch_page_text("https://example.com")

        self.assert_error(result, "network_error")

    def test_page_without_readable_content_returns_typed_extraction_error(self):
        with patch.object(web_fetch, "_fetch_html", return_value=("<html></html>", "https://example.com")), patch.object(
            web_fetch, "_extract_content", return_value=("Example", "  ")
        ):
            result = web_fetch.fetch_page_text("https://example.com")

        self.assert_error(result, "extraction_error")

    def test_success_includes_content_and_final_source_url(self):
        with patch.object(web_fetch, "_fetch_html", return_value=("<html></html>", "https://example.com/final")), patch.object(
            web_fetch, "_extract_content", return_value=("Example", "article body")
        ), patch.object(web_fetch, "_extract_query_from_text", return_value="article body"):
            result = web_fetch.fetch_page_text("https://example.com/start")

        if result["status"] != "ok":
            self.fail(f"Expected a success result, got {result}")
        self.assertEqual(result["requested_url"], "https://example.com/start")
        self.assertEqual(result["final_url"], "https://example.com/final")
        self.assertEqual(result["title"], "Example")
        self.assertEqual(result["content"], "article body")

    def test_skill_endpoint_returns_structured_fetch_result(self):
        fetch_result = {
            "status": "error",
            "requested_url": "https://example.com",
            "error": {"code": "network_error", "message": "offline"},
        }
        with patch.object(server, "append_activity"), patch.object(
            server, "fetch_page_text", return_value=fetch_result
        ):
            response = TestClient(server.app).post(
                "/api/skills/fetch_page_text/invoke",
                json={"arguments": {"url": "https://example.com"}},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "result": fetch_result})


if __name__ == "__main__":
    unittest.main()
