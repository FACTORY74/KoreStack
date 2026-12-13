# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Regression coverage for Deagel's client-rendered article pages.
# ====================================================================================================

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


HERE             = Path(os.environ["KORESTACK_ROOT"]) / "KoreData" / "KoreFeed"
KORE_DATA_ROOT   = HERE.parent
COMMON_CODE_ROOT = KORE_DATA_ROOT / "CommonCode"

for path in (HERE, KORE_DATA_ROOT, COMMON_CODE_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

_TMP_DIR = tempfile.TemporaryDirectory()
os.environ["KOREDATA_DATA_DIR"] = _TMP_DIR.name

from app import ingest


class DeagelIngestTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls) -> None:
        _TMP_DIR.cleanup()

    def test_client_rendered_release_uses_deagel_fallback(self) -> None:
        title = "US Marine Corps Orders Additional Joint Light Tactical Vehicles by 2028"
        body  = " ".join(f"word{index}" for index in range(60))
        html  = f"""
            <html><body>
              <nav>Aerospace Forces Armies Navies</nav>
              <button>Confirm</button>
              {title} {title}
              Released on Friday, December 11, 2026
              {body}
              Source: https://www.example.test/release
              Resources
            </body></html>
        """
        short_generic_result = {"text": "generic " * 42, "title": "", "date": ""}

        with patch.object(ingest.trafilatura, "bare_extraction", return_value=short_generic_result):
            is_article, extracted_title, page_text, published, metadata = ingest._assess_html(
                html,
                "https://www.deagel.com/news/n000029271",
            )

        self.assertTrue(is_article)
        self.assertEqual(extracted_title, title)
        self.assertEqual(published, "2026-12-11 00:00:00")
        self.assertEqual(page_text, body)
        self.assertEqual(metadata["word_count"], 60)

    def test_short_generic_page_is_not_promoted(self) -> None:
        short_generic_result = {"text": "generic " * 42, "title": "Example", "date": ""}

        with patch.object(ingest.trafilatura, "bare_extraction", return_value=short_generic_result):
            is_article, *_ = ingest._assess_html("<html><body>Example</body></html>", "https://example.test/news")

        self.assertFalse(is_article)

    def test_one_good_page_does_not_hide_mostly_failed_feed(self):
        status, stats = ingest._content_stats([1, 0, 0, 0], 0, 1)
        self.assertEqual(status, "poor")
        self.assertEqual(stats["average_quality"], .25)
        self.assertEqual(stats["empty"], 3)

    def test_json_graph_body_survives_empty_generic_extraction(self):
        body = "An article with enough text. " * 55
        html = '<script type="application/ld+json">{"@graph":[{"articleBody":"' + body + '"}]}</script>'
        with patch.object(ingest.trafilatura, "bare_extraction", return_value=None):
            accepted, _, text, _, meta = ingest._assess_html(html, "https://example.test/story")
        self.assertTrue(accepted)
        self.assertEqual(text, body.strip())
        self.assertEqual(meta["extraction_method"], "json_ld")

    def test_article_body_excludes_comments_ads_and_sharing(self):
        body = " ".join(f"Useful story paragraph number {i}." for i in range(48))
        for selector in ('class="entry-content"', 'itemprop="articleBody"', 'class="td-post-content"'):
            html = f"""<article><header>Author links</header><div {selector}>
                <p>{body}</p><div class="ad-slot">Banner</div><div class="social-share">Share</div>
                <p>Closing <strong>statement</strong> here.</p></div>
                <section id="comments">Leave a reply {"reader discussion " * 300}</section>
                <div class="related-posts">Extra links</div></article>"""
            with self.subTest(selector=selector), patch.object(ingest.trafilatura, "bare_extraction", return_value=None):
                accepted, _, text, _, meta = ingest._assess_html(html, "https://example.test/story")
                self.assertTrue(accepted)
                self.assertEqual(meta["extraction_method"], "article_body")
                self.assertEqual(text, body + "\n\nClosing statement here.")

    def test_clean_rss_beats_longer_noisy_page_but_not_when_only_a_teaser(self):
        body = " ".join(f"Full story paragraph number {i}." for i in range(55))
        entry = {"content": [{"type": "text/html", "value": (
            f'<p>{body}</p><aside>More links</aside>The post <a>Story</a> first appeared on <a>News</a>.'
        )}]}
        embedded = ingest._embedded_body(entry)
        self.assertEqual(embedded, body)
        noisy = body + " Related articles Leave a reply " + "reader discussion " * 150
        self.assertEqual(ingest.best_text([("semantic", noisy), ("embedded", embedded)])[1], body)
        self.assertEqual(ingest.best_text([("embedded", "Teaser"), ("trafilatura", body)])[1], body)

    def test_embedded_body_survives_short_summary(self):
        entry = {"summary":"Teaser", "content":[{"value":"short"}, {"value":"<p>Long article body</p>"}]}
        self.assertEqual(ingest._rss_entry_summary(entry), "Teaser")
        self.assertEqual(ingest._embedded_body(entry), "Long article body")

    def test_duplicate_link_does_not_end_crawl(self):
        from types import SimpleNamespace
        base = "https://example.test/"
        def links(html, url):
            return [base + str(i) for i in range(5)] if url == base else [base, base + "story"]
        with (patch.object(ingest, "_extract_links", side_effect=links),
              patch.object(ingest.httpx, "get", side_effect=lambda u, **kw: SimpleNamespace(url=u,text=u,raise_for_status=lambda:None)) as get,
              patch.object(ingest, "_assess_html", return_value=(False,"","","",{})),
              patch.object(ingest, "_log"), patch.object(ingest, "update_feed_status"),
              patch.object(ingest, "update_feed_last_fetched")):
            ingest.ingest_web_feed({"id":"test","name":"test","url":base})
        self.assertEqual([c.args[0] for c in get.call_args_list].count(base + "story"), 1)

    def test_rss_entry_summary_prefers_summary_then_atom_content(self) -> None:
        self.assertEqual(
            ingest._rss_entry_summary({"summary": "<p>Public &amp; useful summary.</p>"}),
            "Public & useful summary.",
        )
        self.assertEqual(
            ingest._rss_entry_summary({"content": [{"value": "<p>Atom fallback.</p>"}]}),
            "Atom fallback.",
        )


if __name__ == "__main__":
    unittest.main()
