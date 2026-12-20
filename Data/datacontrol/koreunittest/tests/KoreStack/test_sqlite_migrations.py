import os
import sqlite3
import sys
import unittest
from pathlib import Path

KORESTACK_ROOT = str(Path(os.environ["KORESTACK_ROOT"]))
if KORESTACK_ROOT not in sys.path:
    sys.path.insert(0, KORESTACK_ROOT)

from KoreCommon.sqlite_migrations import (
    SQLiteMigration,
    SQLiteMigrationError,
    apply_sqlite_migrations,
    execute_sql_script,
)


class SQLiteMigrationTests(unittest.TestCase):
    def test_migration_preserves_existing_transaction(self) -> None:
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute("CREATE TABLE state (value TEXT)")
            connection.execute("INSERT INTO state VALUES ('pending')")
            migration = SQLiteMigration(1, "initial", lambda conn: conn.execute("CREATE TABLE other (id)"))

            with self.assertRaisesRegex(SQLiteMigrationError, "active transaction"):
                apply_sqlite_migrations(connection, (migration,), database_label="test.db")

            self.assertTrue(connection.in_transaction)
            self.assertEqual(connection.execute("SELECT value FROM state").fetchone()[0], "pending")
            connection.commit()
        finally:
            connection.close()

    def test_concurrent_initializers_do_not_repeat_migration(self):
        from concurrent.futures import ThreadPoolExecutor
        from tempfile import TemporaryDirectory
        from threading import Barrier
        ready = Barrier(2, timeout=5)
        def initialise(path):
            conn = sqlite3.connect(path)
            try:
                conn.set_trace_callback(lambda sql: ready.wait() if sql == "BEGIN IMMEDIATE" else None)
                migration = SQLiteMigration(1, "once", lambda db: db.execute("CREATE TABLE once_only(id)"))
                return apply_sqlite_migrations(conn, (migration,), database_label="test")
            finally:
                conn.close()
        with TemporaryDirectory() as tmp, ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(initialise, [Path(tmp) / "sample.db"] * 2)), [1, 1])

    def test_migrations_are_ordered_and_failure_rolls_back(self) -> None:
        connection = sqlite3.connect(":memory:")

        def fail_after_write(conn: sqlite3.Connection) -> None:
            conn.execute("INSERT INTO state VALUES ('partial')")
            raise ValueError("failed")

        try:
            migrations = (
                SQLiteMigration(
                    1,
                    "create state table",
                    lambda conn: conn.execute("CREATE TABLE state (value TEXT)"),
                ),
                SQLiteMigration(
                    2,
                    "failing migration",
                    fail_after_write,
                ),
            )

            with self.assertRaisesRegex(SQLiteMigrationError, "transaction was rolled back"):
                apply_sqlite_migrations(
                    connection,
                    migrations,
                    database_label="test.db",
                )

            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM state").fetchone()[0], 0)
        finally:
            connection.close()

    def test_migration_script_handles_semicolons_inside_strings(self) -> None:
        connection = sqlite3.connect(":memory:")
        try:
            execute_sql_script(
                connection,
                "CREATE TABLE sample (value TEXT); INSERT INTO sample VALUES ('a;b');",
            )
            value = connection.execute("SELECT value FROM sample").fetchone()[0]
        finally:
            connection.close()

        self.assertEqual(value, "a;b")

    def test_database_newer_than_supported_fails_explicitly(self) -> None:
        connection = sqlite3.connect(":memory:")
        try:
            connection.execute("PRAGMA user_version = 2")
            migrations = (
                SQLiteMigration(1, "initial", lambda _conn: None),
            )

            with self.assertRaisesRegex(SQLiteMigrationError, "newer than supported"):
                apply_sqlite_migrations(
                    connection,
                    migrations,
                    database_label="test.db",
                )
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
