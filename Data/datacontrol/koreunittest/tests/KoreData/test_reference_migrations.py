import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(os.environ["KORESTACK_ROOT"])
for path in (
    REPO_ROOT / "KoreData" / "CommonCode",
    REPO_ROOT / "KoreData" / "KoreReference",
):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app import database


class KoreReferenceMigrationTests(unittest.TestCase):
    def test_legacy_article_metadata_migrates_once(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "reference.db"
            with closing(sqlite3.connect(db_path)) as connection:
                with connection:
                    connection.executescript(
                        """
                        CREATE TABLE articles (
                            id INTEGER PRIMARY KEY,
                            title TEXT NOT NULL,
                            redirect_to TEXT,
                            summary TEXT,
                            body TEXT,
                            word_count INTEGER,
                            sections TEXT,
                            categories TEXT,
                            source TEXT,
                            source_id TEXT,
                            source_hash TEXT,
                            added_at TEXT,
                            updated_at TEXT
                        );
                        INSERT INTO articles (
                            id, title, body, sections, categories, source, source_id,
                            source_hash, added_at, updated_at
                        ) VALUES (1, 'Article', 'searchable article body', '[]', 'old', 'feed',
                                  'source-1', 'hash', 'old', 'old');
                        CREATE INDEX idx_articles_source ON articles(source);
                        CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT);
                        CREATE TABLE article_categories (article_id INTEGER, category_id INTEGER);
                        """
                    )

            with patch.object(database, "_DB_PATH", db_path):
                database.init_db()

            with closing(sqlite3.connect(db_path)) as connection:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(articles)")
                }
                body_type = connection.execute(
                    "SELECT typeof(body) FROM articles WHERE id=1"
                ).fetchone()[0]
                fts_matches = connection.execute(
                    "SELECT rowid FROM articles_fts WHERE articles_fts MATCH 'searchable'"
                ).fetchall()
                old_tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }

        self.assertEqual(version, 1)
        self.assertEqual(
            columns,
            {"id", "title", "redirect_to", "summary", "body", "word_count", "facts"},
        )
        self.assertEqual(body_type, "blob")
        self.assertEqual([row[0] for row in fts_matches], [1])
        self.assertNotIn("categories", old_tables)
        self.assertNotIn("article_categories", old_tables)


if __name__ == "__main__":
    unittest.main()
