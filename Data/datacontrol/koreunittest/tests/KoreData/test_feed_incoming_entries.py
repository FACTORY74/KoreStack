# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Regression coverage for KoreFeed's append-only incoming-entry receipt ledger.
# ====================================================================================================

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import uuid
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

import app.database as feed_database

from app.database import get_incoming_entries, insert_entry, list_domains, release_all_cached_connections


class IncomingEntryLedgerTests(unittest.TestCase):
    def test_search_includes_end_day_but_honours_exact_cutoff(self):
        domain = f"dated-{uuid.uuid4().hex}"
        for i, stamp in enumerate(("2025-01-02 10:00:00", "2025-01-02T23:59:59Z", "2025-01-03", "bad")):
            insert_entry(domain, "Example", f"Energy {i}", f"https://example.test/{i}", stamp, {}, "body")
        for end, expected in (("2025-01-02", 2), ("2025-01-02T10:00:00Z", 1)):
            rows, errors = feed_database.search_entries_detailed(domain, "Energy", since="2025-01-02", until=end)
            self.assertFalse(errors)
            self.assertEqual(len(rows), expected)

    def test_source_filter_applies_before_pagination_and_excludes_deleted_entries(self):
        domain = f"filtered-{uuid.uuid4().hex}"
        source = "News & Reports + 100%"
        for day, name in enumerate([source, source, "Other", source], 1):
            insert_entry(domain, name, str(day), f"https://example.test/{day}", f"2026-12-0{day}", {}, "body")
        latest = feed_database.get_entries(domain, limit=1)[0]
        feed_database.delete_entry(domain, latest["id"])
        rows = feed_database.get_entries(domain, limit=1, offset=1, feed_name=source)
        self.assertEqual([row["headline"] for row in rows], ["1"])
        self.assertEqual(feed_database.get_feed_counts(domain)[source], 2)
        self.assertEqual(feed_database.get_entries(domain, feed_name="News"), [])

    def test_interrupted_receipt_is_replayed_once(self):
        domain = f"incoming-{uuid.uuid4().hex}"
        with patch.object(feed_database, "_record_incoming_entry", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                insert_entry(domain, "feed", "title", "https://example.test/replay", "", {}, "body")
        feed_database.init_db(domain)
        feed_database.init_db(domain)
        self.assertEqual(len([r for r in get_incoming_entries() if r["domain"] == domain]), 1)

    @classmethod
    def tearDownClass(cls) -> None:
        release_all_cached_connections()
        _TMP_DIR.cleanup()

    def test_new_entry_creates_receipt_with_global_id_and_utc_time(self) -> None:
        domain = f"incoming-{uuid.uuid4().hex}"
        self.assertTrue(
            insert_entry(
                domain    = domain,
                feed_name = "Example feed",
                headline  = "Example headline",
                url       = "https://example.test/entry",
                published = "2026-12-13 12:00:00",
                metadata  = {},
                page_text = "Example page text",
            )
        )

        receipts = get_incoming_entries()
        receipt  = next(item for item in receipts if item["domain"] == domain)

        self.assertEqual(receipt["feed_name"], "Example feed")
        self.assertEqual(receipt["headline"], "Example headline")
        self.assertEqual(receipt["url"], "https://example.test/entry")
        self.assertTrue(receipt["incoming_id"])
        self.assertTrue(receipt["received_at"].endswith("Z"))
        self.assertNotIn("incoming_entries", list_domains())

    def test_upgrade_refreshes_search_without_duplicate_receipt(self):
        domain = f"upgrade-{uuid.uuid4().hex}"
        def save(body):
            return insert_entry(domain, "feed", "Story", "https://example.test/a", "", {}, body)
        self.assertTrue(save("teaser"))
        self.assertFalse(save("Searchable complete text. " * 60))
        self.assertFalse(save("short"))
        with feed_database.db_connection(domain) as db:
            self.assertEqual(db.execute("SELECT rowid FROM entries_fts WHERE entries_fts MATCH 'searchable'").fetchone()[0], 1)
            db.execute("UPDATE entries SET deleted=1")
        self.assertFalse(save("Even more searchable complete text. " * 200))
        self.assertEqual(sum(r["domain"] == domain for r in get_incoming_entries()), 1)

    def test_clean_body_can_replace_longer_page_with_comments(self):
        domain = f"clean-{uuid.uuid4().hex}"
        body = " ".join(f"Article paragraph number {i}." for i in range(80))
        def save(text, method):
            return insert_entry(domain, "feed", "Article", "https://example.test/story", "",
                                {"extraction_method": method}, text)
        noisy = body + " Related articles Leave a reply " + "readercomment " * 200
        self.assertTrue(save(noisy, "semantic"))
        self.assertFalse(save("Unrelated article. " * 125, "embedded"))
        self.assertFalse(save(body, "article_body"))
        with feed_database.db_connection(domain) as db:
            self.assertEqual(db.execute("SELECT page_text FROM entries").fetchone()[0], body)
            self.assertIsNone(db.execute("SELECT rowid FROM entries_fts WHERE entries_fts MATCH 'readercomment'").fetchone())
        self.assertEqual(sum(r["domain"] == domain for r in get_incoming_entries()), 1)

    def test_receipt_ledger_keeps_only_its_newest_entries(self) -> None:
        domain = f"ledger-cap-{uuid.uuid4().hex}"
        with patch.object(feed_database, "_MAX_INCOMING_ENTRIES", 2):
            for number in range(3):
                self.assertTrue(
                    insert_entry(
                        domain    = domain,
                        feed_name = "Example feed",
                        headline  = f"Entry {number}",
                        url       = f"https://example.test/entry-{number}",
                        published = "2026-12-13 12:00:00",
                        metadata  = {},
                        page_text = "Example page text",
                    )
                )

        receipts = [item for item in get_incoming_entries() if item["domain"] == domain]

        self.assertEqual(len(receipts), 2)
        self.assertEqual({item["headline"] for item in receipts}, {"Entry 1", "Entry 2"})


if __name__ == "__main__":
    unittest.main()
