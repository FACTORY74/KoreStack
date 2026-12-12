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
