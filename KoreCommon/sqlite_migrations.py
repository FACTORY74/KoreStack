from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Callable, Sequence


MigrationAction = Callable[[sqlite3.Connection], None]


@dataclass(frozen=True)
class SQLiteMigration:
    version: int
    name: str
    apply: MigrationAction


class SQLiteMigrationError(RuntimeError):
    """Raised when a database cannot be advanced to its declared schema."""


def execute_sql_script(connection: sqlite3.Connection, script: str) -> None:
    statement = ""
    for character in script:
        statement += character
        if character == ";" and sqlite3.complete_statement(statement):
            if statement.strip():
                connection.execute(statement)
            statement = ""
    if statement.strip():
        if not sqlite3.complete_statement(statement):
            raise ValueError("SQL migration script ends with an incomplete statement.")
        connection.execute(statement)


def apply_sqlite_migrations(
    connection: sqlite3.Connection,
    migrations: Sequence[SQLiteMigration],
    *,
    database_label: str,
) -> int:
    versions = [migration.version for migration in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise ValueError("SQLite migrations must be ordered contiguously from version 1.")

    current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
    latest_version = versions[-1] if versions else 0
    if current_version > latest_version:
        raise SQLiteMigrationError(
            f"{database_label} schema version {current_version} is newer than supported "
            f"version {latest_version}."
        )

    for migration in migrations:
        if migration.version <= current_version:
            continue
        if connection.in_transaction:
            raise SQLiteMigrationError(
                f"Cannot migrate {database_label} while the connection has an active transaction."
            )
        try:
            connection.execute("BEGIN IMMEDIATE")
            current_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if current_version > latest_version:
                raise SQLiteMigrationError(f"{database_label} advanced beyond supported version {latest_version}.")
            if current_version >= migration.version:
                connection.commit()
                continue
            migration.apply(connection)
            connection.execute(f"PRAGMA user_version = {migration.version}")
            connection.commit()
        except Exception as exc:
            connection.rollback()
            raise SQLiteMigrationError(
                f"Migration {migration.version} ({migration.name}) failed for "
                f"{database_label}; the migration transaction was rolled back."
            ) from exc
        current_version = migration.version

    return current_version
