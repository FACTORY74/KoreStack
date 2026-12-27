"""Offline checks for evidence selection, scoped expansion and incomplete searches."""
import asyncio
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreData" / "KoreDataGateway"))
from app.gateway_research import passage, possible_conflicts, research
from app.gateway_search import _map_rag_chunk, fuse_results, parse_artifact_ref


def hit(key, title="Example", **extra):
    return dict(artifact_ref=f"reference_article|title={key}", title=title, **extra)


class ResearchTests(unittest.IsolatedAsyncioTestCase):
    def test_article_navigation_is_not_evidence(self):
        self.assertIsNone(passage("Weather forecast\nAI narration\nSubscribe to Tech Weekly", ["AI", "tech"], article=True))

    async def test_publication_window_applies_to_follow_ups(self):
        dates = ["2025-01-01T23:59:59Z", "2025-01-02T23:59:59Z", "2025-01-03", None]
        rows = [dict(artifact_ref=f"feed_entry|id={i}|domain=example", title=f"Energy market {i}",
                     published_at=stamp, ingested_at="2025-01-02") for i, stamp in enumerate(dates)]
        search = AsyncMock(return_value={"status": "ok", "results_by_domain": {"feeds": rows}})
        read = AsyncMock(return_value={"page_text": "Energy prices rose today."})
        answer = await research(["Energy"], search=search, read=read, read_book=AsyncMock(),
                                since="2025-01-02", until="2025-01-02")
        self.assertEqual([row["published_at"] for row in answer["results"]], [dates[1]])
        self.assertEqual(read.await_count, 1)
        self.assertEqual(search.await_count, 2)
        for call in search.await_args_list:
            request = call.args[0]
            self.assertEqual((request.since, request.until, request.domains), ("2025-01-02", "2025-01-02", ["feeds"]))

    def test_fusion_votes_diversity_and_intent(self):
        a, b = hit("a", score=1e9), hit("b", score=-1e9)
        c = hit("c", published_at=datetime.now(timezone.utc).isoformat())
        batch = ("example", {"reference": [a, b], "feeds": [c]})
        self.assertEqual([a["artifact_ref"], c["artifact_ref"]], [r["artifact_ref"] for r in fuse_results([batch], 2)])
        self.assertEqual("feeds", fuse_results([batch], 1, "recent")[0]["domain"])
        self.assertEqual("reference", fuse_results([batch], 1, "background")[0]["domain"])
        votes = [batch, ("example", {"reference": [b]})]
        self.assertEqual(b["artifact_ref"], fuse_results(votes, 1)[0]["artifact_ref"])

    def test_syndication_preserves_disagreement(self):
        text = "An independent panel of experts reports that the sample contained exactly 75 items after review."
        rows = [hit("a", snippet=text), hit("b", snippet=text + " Today."), hit("c", snippet=text.replace("75", "76"))]
        result = fuse_results([("sample", {"reference": rows})], 5)
        self.assertEqual(2, len(result))
        for row in result:
            row["passage"] = passage(row["snippet"], ["sample"])
        self.assertEqual([{"results": [1, 2], "check": "numbers"}], possible_conflicts(result))
        result[1]["passage"]["text"] = text.replace("contained", "did not contain")
        self.assertEqual("negation", possible_conflicts(result)[0]["check"])

    def test_chunk_reference_carries_escaped_index(self):
        mapped = _map_rag_chunk({"id": 4, "db": "a|b x"}, {"korerag_url": "http://localhost"})
        self.assertEqual(("rag_chunk", {"id": "4", "db": "a|b x"}), parse_artifact_ref(mapped["artifact_ref"]))

    def test_passages_are_verbatim_with_absolute_offsets(self):
        text = "irrelevant " * 250 + "focused phrase plus surrounding evidence"
        result = passage(text, ["focused phrase"], 400)
        start = result["offset_chars"] - 400
        self.assertEqual(text[start:start + result["length_chars"]], result["text"])
        self.assertIn("focused phrase", result["text"])
        self.assertLessEqual(len(result["text"]), 900)

    async def test_parallel_queries_expansion_and_partial_failure(self):
        searches, reads, active = [], [], set()
        simultaneous = asyncio.Event()

        async def search(req):
            searches.append(req)
            active.add(req.query)
            if len(active) > 1:
                simultaneous.set()
            await asyncio.wait_for(simultaneous.wait(), 1)
            if req.query == "missing":
                raise TimeoutError()
            if req.domains == ["graph"]:
                return dict(status="ok", results_by_domain={"graph": [dict(start="example", end="alternative")]})
            return dict(status="ok", results_by_domain={"reference": [hit("one"), hit("two")]})

        async def read(ref):
            reads.append(ref)
            return {"body": "Example evidence."}

        output = await research(["example", "missing"], search=search, read=read, read_book=None,
                                expansion_budget=2, limit=1)
        self.assertEqual("partial", output["status"])
        self.assertEqual(["missing"], output["assessment"]["uncovered"])
        self.assertEqual(1, len(reads))
        self.assertEqual(4, len(searches))
        self.assertEqual("example alternative", searches[-1].query)

    async def test_library_scope_and_bounds(self):
        row = dict(artifact_ref="library_book|book_id=ref", route_id="ref", offset_chars=700, title="Example title")
        lookup = AsyncMock(return_value=dict(status="ok", results_by_domain={"library": [row]}))
        book = AsyncMock(return_value=dict(chunk="Example passage.", offset_chars=300))
        args = dict(search=lookup, read=None, read_book=book, domains=["library"], expansion_budget=0)
        result = await research(["example"], **args)
        book.assert_awaited_once_with("ref", 300, 16000)
        self.assertEqual(300, result["results"][0]["passage"]["offset_chars"])
        self.assertEqual(["library"], lookup.await_args.args[0].domains)
        for queries in ([], [" "], ["one"] * 5, "one"):
            with self.assertRaises(ValueError):
                await research(queries, **args)
        self.assertEqual(1, lookup.await_count)
