import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(os.environ["KORESTACK_ROOT"])
for path in (REPO_ROOT / "KoreData" / "CommonCode", REPO_ROOT / "KoreData" / "KoreGraph"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app import database


class KoreGraphMigrationTests(unittest.TestCase):
    def test_legacy_aliases_and_relations_migrate_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "graph.db"
            with closing(sqlite3.connect(db_path)) as connection:
                with connection:
                    connection.executescript(
                        """
                        CREATE TABLE vocab (id INTEGER PRIMARY KEY, term TEXT NOT NULL UNIQUE);
                        INSERT INTO vocab (id, term) VALUES (1, 'Boston'), (2, 'MLB');
                        CREATE TABLE vocab_aliases (canonical_id INTEGER, alias TEXT);
                        INSERT INTO vocab_aliases VALUES (1, 'BoSox');
                        CREATE TABLE entities (id INTEGER PRIMARY KEY, name_concept_id INTEGER);
                        INSERT INTO entities VALUES (10, 1), (20, 2);
                        CREATE TABLE relation_types (id INTEGER PRIMARY KEY, label TEXT);
                        INSERT INTO relation_types VALUES (5, 'member_of');
                        CREATE TABLE relations (
                            source_entity_id INTEGER,
                            relation_type_id INTEGER,
                            target_entity_id INTEGER,
                            state INTEGER,
                            score INTEGER
                        );
                        INSERT INTO relations VALUES (10, 5, 20, 1, 200);
                        """
                    )

            with patch.object(database, "_DB_PATH", db_path):
                database.init_db()

            with closing(sqlite3.connect(db_path)) as connection:
                connection.row_factory = sqlite3.Row
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                alias = connection.execute(
                    "SELECT concept_id FROM vocab WHERE term='BoSox'"
                ).fetchone()
                relation = connection.execute(
                    "SELECT subject_concept_id, predicate_concept_id, object_concept_id, state, score "
                    "FROM relations"
                ).fetchone()
                old_tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    )
                }

        self.assertEqual(version, 1)
        self.assertEqual(alias["concept_id"], 1)
        self.assertEqual(tuple(relation), (1, 3, 2, 1, 200))
        self.assertNotIn("entities", old_tables)
        self.assertNotIn("vocab_aliases", old_tables)


if __name__ == "__main__":
    unittest.main()
