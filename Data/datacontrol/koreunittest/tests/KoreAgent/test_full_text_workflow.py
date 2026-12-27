from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


APP_ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreAgent" / "app"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from system_skills.WorkingData.collections import service


class FullTextWorkflowTests(unittest.TestCase):
    session_id = "full_text_workflow_test"

    def setUp(self) -> None:
        service.delete_session_datasets(self.session_id)

    def tearDown(self) -> None:
        service.delete_session_datasets(self.session_id)

    def test_local_research_requires_a_read_and_returned_links(self) -> None:
        from agent.tool_runtime.guards import citation_problem
        from tool_result import ToolCallResult

        self.assertTrue(citation_problem([], "No tool used"))
        url = "https://example.org/source"
        calls = [ToolCallResult("koredata_research", "koredata_research", "", {}, {"results": [{"url": url}]})]
        self.assertFalse(citation_problem(calls, f"[source]({url})"))
        self.assertTrue(citation_problem(calls, "https://example.org/invented"))
        self.assertTrue(citation_problem(calls, "Source name alone"))

    def test_research_evidence_is_readable_and_counted_once(self) -> None:
        from agent.tool_runtime.research_metrics import summarise_research
        from tool_result import ToolCallResult

        row = dict(artifact_ref="ref", title="Example", url="link", passage={"text": "evidence " * 90})
        payload = dict(results=[row], searches=[dict(status="ok", counts={"reference": 1})],
                       assessment=dict(covered=1, queries=2, uncovered=["gap"]))
        manifest = service.auto_route_tool_result("koredata_research", {}, payload, self.session_id)
        self.assertIn("gap", manifest)
        self.assertIn("working_data_get", manifest)
        read = service.dataset_get("koredata_research_1", session_id=self.session_id)
        self.assertEqual(row["passage"], json.loads(read)["records"][0]["passage"])
        calls = [ToolCallResult(name, name, "", {}, result) for name, result in
                 (("koredata_research", payload), ("working_data_get", read))]
        counts = summarise_research(calls)
        self.assertEqual(1, counts["sources"])
        self.assertEqual(2, counts["tools"])
        self.assertEqual(1, counts["covered"])
        self.assertNotIn("evidence", str(counts))

    def test_collection_retains_coverage_and_retrieved_evidence(self) -> None:
        rows = [{"domain": "feeds", "id": i, "title": "Story", "artifact_ref": str(i),
                 "snippet": "preview", "page_text": "Retrieved evidence"} for i in range(5)]
        rows.extend([dict(domain="graph", start="a", connection="relates", end="b"),
                     dict(domain="reference", title="Article", artifact_ref="article")])
        payload = {"results": rows, "status": "partial", "warnings": ["One source unavailable"],
                   "time_window": {"hours": 12}, "follow_up": {"text": "read source"}}
        manifest = service.auto_route_tool_result("koredata_search_recent", {}, payload, self.session_id)
        self.assertIn("One source unavailable", manifest)
        self.assertIn("hours", manifest)
        self.assertNotIn("Retrieved evidence", manifest)
        result = json.loads(service.dataset_get("koredata_search_recent_1", session_id=self.session_id))
        self.assertEqual("Retrieved evidence", result["records"][0]["page_text"])
        self.assertNotIn("snippet", result["records"][0])

    def test_default_projection_shows_graph_and_book_evidence(self) -> None:
        graph = dict(domain="graph", start="a", connection="relates", end="b", source="c")
        book  = dict(route_id="x", quote="exact", citation="source", offset_chars=12)
        for item in (graph, book):
            self.assertEqual(item, service._project_record(item, None, 100))

    def test_explicit_shortlist_batches_automatically(self):
        records = [{"title": str(i), "artifact_ref": f"feed_entry|domain=news|id={i}"} for i in range(8)]
        service.dataset_save("shortlist", records, session_id=self.session_id)
        with patch.object(service, "_expand_records_with_full_text", side_effect=lambda rows, **kw: (rows, [])) as expand:
            result = service.dataset_fetch_full_text("shortlist", indices=list(range(8)), session_id=self.session_id)
        self.assertIn("Created dataset", result)
        self.assertEqual([len(call.args[0]) for call in expand.call_args_list], [5, 3])

    def test_fetch_full_text_instructs_agent_to_read_created_collection(self) -> None:
        service.dataset_save(
            "search_results",
            [{"title": "Example", "artifact_ref": "feed_entry|domain=news|id=1"}],
            session_id=self.session_id,
        )
        expanded_record = {
            "title": "Example",
            "artifact_ref": "feed_entry|domain=news|id=1",
            "page_text": "Retrieved full article text.",
        }

        with patch.object(service, "_expand_records_with_full_text", return_value=([expanded_record], [])):
            result = service.dataset_fetch_full_text("search_results", session_id=self.session_id)

        self.assertIn("Created dataset 'search_results_fulltext'", result)
        self.assertIn("working_data_get(name='search_results_fulltext')", result)
        self.assertIn("to read it before answering the user", result)


if __name__ == "__main__":
    unittest.main()
