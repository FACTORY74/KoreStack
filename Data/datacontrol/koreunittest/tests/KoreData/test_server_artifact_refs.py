# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Test coverage for server artifact refs.
# Exercises the expected behaviour and regression boundaries for this area.
# MARK: FUNCTIONS
# Primary types: ArtifactRefTests.
# Function inventory:
# - test_map_feed_entry_includes_artifact_ref: Implements the test map feed entry includes artifact ref operation for this module.
# - test_parse_reference_artifact_ref_restores_title: Implements the test parse reference artifact ref restores title operation for this module.
# - test_get_full_text_dispatches_feed_ref: Implements the test get full text dispatches feed ref operation for this module.
# - fake_get_feed_entry: Implements the fake get feed entry operation for this module.
# - test_get_full_text_rejects_library_book: Implements the test get full text rejects library book operation for this module.
# - test_api_full_text_delegates_to_ref_dispatcher: Implements the test api full text delegates to ref dispatcher operation for this module.
# - fake_get_full_text: Implements the fake get full text operation for this module.
# - __init__: Implements the   init   operation for this module.
# - json: Implements the json operation for this module.
# - get: Returns this module's primary operation.
# - test_rag_databases_enriched_preserves_base_navigation_on_partial_info: Implements the test rag databases enriched preserves base navigation on partial info operation for this module.
# - test_rag_databases_enriched_falls_back_to_local_db_size: Implements the test rag databases enriched falls back to local db size operation for this module.
# - test_rag_processing_scripts_include_schedule_and_last_run: Implements the test rag processing scripts include schedule and last run operation for this module.
# - test_normalize_rag_processing_schedule_rejects_unknown_values: Implements the test normalize rag processing schedule rejects unknown values operation for this module.
# ====================================================================================================

import sys
import json
import tempfile
import os
from pathlib import Path
import unittest
from datetime import datetime, timedelta, timezone


SERVICE_ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreData" / "KoreDataGateway"
COMMON_CODE_ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreData" / "CommonCode"
if str(COMMON_CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(COMMON_CODE_ROOT))
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from app import server  # noqa: E402


class ArtifactRefTests(unittest.IsolatedAsyncioTestCase):
    def test_feed_exclusion_warning_does_not_rewrite_queries(self) -> None:
        for query, expected in (("a OR b NOT c", True), ("(a OR b) NOT c", False), ('"a or b" NOT c', False)):
            raw = dict(query=query, domains_searched=["feeds"], warnings=[], results=[])
            tool = server._search_tool_result(raw)
            self.assertEqual(expected, bool(tool["warnings"]))
            self.assertEqual(query, tool["query"])
            self.assertEqual([], raw["warnings"])

    def test_research_manifests_match_domains_and_keep_writes_separate(self) -> None:
        skills = {}
        for name in ("KoreDataGateway", "KoreGraph"):
            path = SERVICE_ROOT.parent / name / "skill_registration.json"
            for skill in json.loads(path.read_text(encoding="utf-8"))["skills"]:
                skills[skill["name"]] = {tool["name"]: tool for tool in skill["tools"]}
        self.assertFalse(any("koredata_search" in tools for tools in skills.values()))
        search = skills["koreresearch"]["koredata_research"]
        props = search["parameters"]["properties"]
        self.assertEqual(list(server.SEARCH_DOMAINS), props["domains"]["items"]["enum"])
        self.assertTrue(all(prop.get("description") for prop in props.values()))
        self.assertIn("koredata_get_full_text", skills["koreresearch"])
        self.assertIn("koredata_update_library_book", skills["korelibrary_edit"])
        self.assertIn("graph_connection_delete", skills["koregraph_edit"])
        self.assertFalse(set(skills["koregraph"]) & set(skills["koregraph_edit"]))
        self.assertFalse(set(skills["koreresearch"]) & set(skills["korelibrary_edit"]))

    def test_search_tools_keep_evidence_and_failure_metadata_without_duplicate_rows(self) -> None:
        rows = [
            dict(domain="reference", artifact_ref="reference_article|title=A", snippet="a" * 900, summary="full"),
            dict(domain="graph", start="a", connection="relates", end="b"),
            dict(domain="library", route_id="book", citation="page", offset_chars=150, quote="quote"),
        ]
        payload = dict(results=rows, results_by_domain={"reference": rows[:1]}, status="partial",
                       domain_statuses={"feeds": {"status": "error", "error": "offline"}, "library": {"status": "ok"}},
                       warnings=["offline"], result_counts_by_domain={"reference": 1, "feeds": 0})
        compact = server._search_tool_result(payload)
        self.assertNotIn("results_by_domain", compact)
        self.assertEqual(3, compact["returned"])
        self.assertEqual({"library", "graph", "text"}, set(compact["follow_up"]))
        self.assertEqual("offline", compact["domain_statuses"]["feeds"]["error"])
        self.assertEqual(rows[1:], compact["results"][1:])
        self.assertEqual(400, len(compact["results"][0]["snippet"]))
        self.assertEqual(900, len(payload["results_by_domain"]["reference"][0]["snippet"]))
        self.assertEqual("full", rows[0]["summary"])

    async def test_recent_search_enforces_exact_published_at_boundary(self) -> None:
        now = datetime.now(timezone.utc)
        original = server.api_search
        requested = None

        async def fake_api_search(request):
            nonlocal requested
            requested = request
            return {
                "query": request.query,
                "results": [
                    {"title": "Fresh", "published_at": (now - timedelta(hours=1)).isoformat()},
                    {"title": "Future", "published_at": (now + timedelta(hours=1)).isoformat()},
                    {"title": "Stale", "published_at": (now - timedelta(hours=49)).isoformat()},
                    {"title": "Unknown date", "published_at": ""},
                ],
                "warnings": [],
            }

        server.api_search = fake_api_search
        try:
            result = await server.koredata_search_recent("technology", hours=48)
        finally:
            server.api_search = original

        self.assertEqual(requested.domains, ["feeds"])
        self.assertEqual([item["title"] for item in result["results"]], ["Fresh"])
        self.assertEqual(result["time_window"]["hours"], 48)
        self.assertIn("since_utc", result["time_window"])
        self.assertIn("without a parseable published_at timestamp", result["warnings"][0])

    def test_map_feed_entry_includes_artifact_ref(self) -> None:
        mapped = server._map_feed_entry(
            {
                "domain": "tech",
                "id": 42,
                "headline": "Drone News",
                "page_text": "A" * 500,
            }
        )

        self.assertEqual(mapped["artifact_ref"], "feed_entry|domain=tech|id=42")
        self.assertEqual(mapped["snippet"], "A" * 300)

    def test_parse_reference_artifact_ref_restores_title(self) -> None:
        mapped = server._map_ref_article({"title": "History of Flight/Drone?", "summary": "Test"})

        self.assertEqual(
            mapped["artifact_ref"],
            "reference_article|title=History%20of%20Flight%2FDrone%3F",
        )
        kind, parts = server._parse_artifact_ref(mapped["artifact_ref"])
        self.assertEqual(kind, "reference_article")
        self.assertEqual(parts["title"], "History of Flight/Drone?")

    async def test_get_full_text_dispatches_feed_ref(self) -> None:
        original = server.koredata_get_feed_entry

        async def fake_get_feed_entry(domain: str, entry_id: int) -> dict:
            return {"domain": domain, "entry_id": entry_id, "page_text": "full"}

        server.koredata_get_feed_entry = fake_get_feed_entry
        try:
            result = await server.koredata_get_full_text("feed_entry|domain=tech|id=42")
        finally:
            server.koredata_get_feed_entry = original

        self.assertEqual(result["domain"], "tech")
        self.assertEqual(result["entry_id"], 42)
        self.assertEqual(result["page_text"], "full")

    async def test_get_full_text_rejects_library_book(self) -> None:
        result = await server.koredata_get_full_text("library_book|book_id=sciencehistory%3A6")

        self.assertIn("chunked by design", result["error"])
        self.assertIn("sciencehistory:6", result["error"])

    async def test_api_full_text_delegates_to_ref_dispatcher(self) -> None:
        original = server.koredata_get_full_text

        async def fake_get_full_text(refid: str) -> dict:
            return {"artifact_ref": refid, "body": "full"}

        server.koredata_get_full_text = fake_get_full_text
        try:
            result = await server.api_full_text(server._FullTextRequest(refid="feed_entry|domain=tech|id=42"))
        finally:
            server.koredata_get_full_text = original

        self.assertEqual(result["artifact_ref"], "feed_entry|domain=tech|id=42")
        self.assertEqual(result["body"], "full")

    async def test_rag_databases_enriched_preserves_base_navigation_on_partial_info(self) -> None:
        class _Response:
            def __init__(self, status_code: int, payload: object) -> None:
                self.status_code = status_code
                self._payload    = payload

            def json(self) -> object:
                return self._payload

        class _Client:
            async def get(self, path: str):
                if path == "/databases":
                    return _Response(
                        200,
                        [{
                            "id":         "alpha",
                            "navigation": {"type": "hansard"},
                            "managed_by": "ingestor",
                        }],
                    )
                if path == "/databases/alpha/info":
                    return _Response(
                        200,
                        {
                            "id":            "alpha",
                            "db_size_bytes": 1024,
                        },
                    )
                raise AssertionError(f"unexpected path: {path}")

        original_rag_client = server._rag_client
        try:
            server._rag_client = _Client()
            enriched = await server._rag_databases_enriched()
        finally:
            server._rag_client = original_rag_client

        self.assertEqual(len(enriched), 1)
        self.assertEqual(enriched[0]["id"], "alpha")
        self.assertEqual(enriched[0]["navigation"], {"type": "hansard"})
        self.assertEqual(enriched[0]["db_size_bytes"], 1024)

    async def test_rag_databases_enriched_falls_back_to_local_db_size(self) -> None:
        class _Response:
            def __init__(self, status_code: int, payload: object) -> None:
                self.status_code = status_code
                self._payload    = payload

            def json(self) -> object:
                return self._payload

        class _Client:
            async def get(self, path: str):
                if path == "/databases":
                    return _Response(200, [{"id": "alpha"}])
                if path == "/databases/alpha/info":
                    return _Response(200, {"id": "alpha", "db_size_bytes": None})
                raise AssertionError(f"unexpected path: {path}")

        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp)
            db_dir   = base_dir / "RAG" / "databases" / "alpha"
            db_path  = db_dir / "alpha.db"
            db_dir.mkdir(parents=True, exist_ok=True)
            db_path.write_bytes(b"x" * 4096)

            original_rag_client        = server._rag_client
            original_get_koredata_dir  = server.get_koredata_dir
            try:
                server._rag_client       = _Client()
                server.get_koredata_dir  = lambda: base_dir
                enriched                 = await server._rag_databases_enriched()
            finally:
                server._rag_client       = original_rag_client
                server.get_koredata_dir  = original_get_koredata_dir

        self.assertEqual(len(enriched), 1)
        self.assertEqual(enriched[0]["db_size_bytes"], 4096)

    def test_rag_processing_scripts_include_schedule_and_last_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_dir        = Path(tmp)
            script_dir      = base_dir / "RAG" / "databases" / "alpha"
            descriptor_path = script_dir / "alpha.json"
            script_dir.mkdir(parents=True, exist_ok=True)
            (script_dir / "ingest.py").write_text("print('ok')\n", encoding="utf-8")
            descriptor_path.write_text(
                (
                    "{\n"
                    '  "display_name": "Alpha",\n'
                    '  "managed_by": "ingestor",\n'
                    '  "schedule": "weekly",\n'
                    '  "sync": {"last_run": "2026-06-16 21:30:45", "last_ingest_completed_at": "2026-06-16 21:42:03", "last_date_ingested": "2026-06-15", "status": "complete"}\n'
                    "}\n"
                ),
                encoding="utf-8",
            )

            original_get_koredata_dir = server.get_koredata_dir
            try:
                server.get_koredata_dir = lambda: base_dir
                scripts = server._rag_processing_scripts({"alpha"})
            finally:
                server.get_koredata_dir = original_get_koredata_dir

        self.assertEqual(len(scripts), 1)
        self.assertEqual(scripts[0]["id"], "alpha")
        self.assertEqual(scripts[0]["schedule"], "weekly")
        self.assertEqual(scripts[0]["last_run"], "2026-06-16 21:30:45")
        self.assertTrue(scripts[0]["has_database"])

    def test_normalize_rag_processing_schedule_rejects_unknown_values(self) -> None:
        self.assertEqual(server._normalize_rag_processing_schedule("manual"), "manual")
        self.assertEqual(server._normalize_rag_processing_schedule("daily"), "daily")
        self.assertEqual(server._normalize_rag_processing_schedule("monthly"), "monthly")
        self.assertEqual(server._normalize_rag_processing_schedule("yearly"), "manual")


if __name__ == "__main__":
    unittest.main()
