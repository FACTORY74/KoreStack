"""Inspect real, isolated deliverables rather than worker claims."""
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(os.environ["KORESTACK_ROOT"])
sys.path.insert(0, str(ROOT / "KoreAgent" / "app"))

from task_verification import inspect_files  # noqa: E402


class TaskVerification(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=ROOT)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        patcher = patch("KoreCommon.datauser_fs.get_datauser_root", return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def inspect(self, text, criteria, name="out.html"):
        (self.root / name).write_text(text, encoding="utf-8")
        ref = SimpleNamespace(kind="file", reference=name)
        step = SimpleNamespace(attempt=SimpleNamespace(evidence_refs=[ref]))
        return inspect_files({"criteria": criteria, "outputs": ["intermediate.txt"]}, step)[0]

    def test_digest_visible_summary_words(self):
        text = "<html><head><title>News</title></head><body><h1>Today</h1>" + "".join(
            f'<article><h2>Story {n}</h2><div class="metadata">By an author</div>'
            f'<p>{"word " * 298}two <b>more</b></p><time>2026-12-22</time>'
            f'<a href="https://example.test/{n}">Source</a></article>' for n in range(10)
        ) + "</body></html>"
        criteria = ("Exactly ten distinct, relevant articles, each containing exactly 300 words, "
                    "a source link and publication date where available. Distinct source URLs.")
        result = self.inspect(text, criteria)
        self.assertEqual((result["articles"], result["words"], result["source_urls"]), (10, 3000, 10))
        self.assertIn([300] * 10, [c["observed"] for c in result["checks"]])
        with self.assertRaisesRegex(ValueError, "article 1: measured 299"):
            self.inspect(text.replace("two ", "", 1), criteria)
        with self.assertRaisesRegex(ValueError, "article 2: duplicate source"):
            self.inspect(text.replace("test/1", "test/0"), criteria)
        with self.assertRaisesRegex(ValueError, "article 3: measured 0.*source"):
            self.inspect(text.replace("https://example.test/2", "#"), criteria)
        with self.assertRaisesRegex(ValueError, "article 1: measured 299"):
            self.inspect(text.replace("two ", "", 1),
                         "Verify ten distinct, relevant stories, each with exactly 300 visible summary words, "
                         "a source link and date where available.")

    def test_sections_and_document_are_independent(self):
        text = "# Report\n## First\nOne two\n## Second\nthree four five"
        result = self.inspect(text, "Exactly 2 sections. At least 2 words per section. Exactly 5 words.", "out.md")
        self.assertEqual(result["words"], 5)
        with self.assertRaisesRegex(ValueError, "section 2: measured 3"):
            self.inspect(text, "Each section must be exactly 2 words.", "out.md")
        with self.assertRaisesRegex(ValueError, "measured 5; required exactly 4"):
            self.inspect(text, "Exactly 4 words.", "out.md")
        with self.assertRaisesRegex(ValueError, "missing section"):
            self.inspect("just prose", "at least 1 word per section", "out.txt")

    def test_structural_fallback_and_hidden_content(self):
        text = "<h1>Title</h1><h2>First</h2><p>one <em>two</em></p><h2>Second</h2><p>three four</p>"
        self.inspect(text, "2 articles with exactly 2 words each.")
        self.inspect("<p>one two</p><p>three four</p>", "Two articles, each with a 2-word summary.")
        with self.assertRaisesRegex(ValueError, "section 2: measured 1"):
            self.inspect(text.replace("four", "<span hidden>four</span><script>extra</script>"),
                         "Exactly 2 words in each section.")

    def test_comparison_cites_both_sources_across_the_document(self):
        criteria = "Cite both source URLs from the Markdown files and identify specific supporting facts from each."
        text = "## Recommendation\nKeep both.\n## Evidence\nhttps://one.test\nhttps://two.test"
        self.inspect(text, criteria, "comparison.md")
        with self.assertRaisesRegex(ValueError, "at least 2 source_urls"):
            self.inspect(text.replace("two.test", "one.test"), criteria, "comparison.md")

    def test_sources_and_dates_are_checked_when_requested(self):
        text = ('<article>News <a href="https://example.test/1">Source</a></article>'
                '<article>More <a href="https://example.test/1">Source</a></article>')
        self.inspect(text, "Each article needs a source link and date where available.")
        with self.assertRaisesRegex(ValueError, "article 1: measured 0.*date"):
            self.inspect(text, "Each article needs a source link and publication date.")
        with self.assertRaisesRegex(ValueError, "article 2: duplicate source"):
            self.inspect(text, "Two articles. Source URLs must be distinct.")
        with self.assertRaisesRegex(ValueError, "article 2: missing content"):
            self.inspect(text.replace("More ", ""), "Exactly 2 articles.")
        self.inspect("https://one.test https://two.test", "Exactly 2 distinct source URLs", "out.txt")

    def test_outputs_fallback_and_missing_evidence(self):
        task = {"deliverable": "HTML report", "criteria": "Exactly 2 words"}
        with self.assertRaisesRegex(ValueError, "file evidence"):
            inspect_files(task, SimpleNamespace())
        task["outputs"] = ["saved.html"]
        with self.assertRaisesRegex(ValueError, "Missing or empty"):
            inspect_files(task, SimpleNamespace())
        path = self.root / "saved.html"
        path.write_text("<p>two words</p>", encoding="utf-8")
        self.assertEqual(inspect_files(task, SimpleNamespace())[0]["words"], 2)
        task["outputs"] = ["missing.txt"]
        self.assertEqual(inspect_files(task, SimpleNamespace(output="saved.html"))[0]["path"], "saved.html")
        for content in ("", "<p>[placeholder]</p>", "<h1>Only title</h1>", "not html", "<article>two words"):
            with self.subTest(content=content), self.assertRaises(ValueError):
                self.inspect(content, "")
        self.assertEqual(inspect_files({"objective": "Monitor messages"}, SimpleNamespace()), [])
