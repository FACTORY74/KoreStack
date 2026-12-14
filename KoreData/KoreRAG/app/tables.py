"""User-managed structured tables and saved browsing configuration."""

import json
import math
import re
import sqlite3
from typing import Any

from app.database import db_connection


_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_VIEWS_TABLE = "_korerag_table_views"
_COLUMN_TYPES = {"TEXT", "INTEGER", "REAL"}


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _new_name(name: str) -> str:
    name = name.strip().lower()
    if not _NAME_RE.fullmatch(name) or name.startswith(("sqlite_", "chunks", "_korerag")):
        raise ValueError("Names must start with a letter and use only a-z, 0-9 and _. Reserved names cannot be used.")
    return name


def _table_schema(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    entry = conn.execute(
        "SELECT type FROM pragma_table_list WHERE schema='main' AND name=?", (table,),
    ).fetchone()
    if entry is None or entry["type"] != "table" or table.startswith(("sqlite_", "chunks_", "_korerag")):
        raise ValueError("Unknown or protected table.")
    return [dict(row) for row in conn.execute(f"PRAGMA table_xinfo({_quote(table)})")]


def _read_views(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (_VIEWS_TABLE,)).fetchone():
        return {}
    return {
        row["table_name"]: {
            "filter_columns": json.loads(row["filter_columns"]),
            "navigation_column": row["navigation_column"],
        }
        for row in conn.execute(f"SELECT * FROM {_VIEWS_TABLE}")
    }


def list_tables(db: str) -> list[dict[str, Any]]:
    with db_connection(db) as conn:
        views = _read_views(conn)
        tables = []
        for row in conn.execute("SELECT name FROM pragma_table_list WHERE schema='main' AND type='table' ORDER BY name"):
            name = row["name"]
            if name.startswith(("sqlite_", "chunks_", "_korerag")):
                continue
            columns = _table_schema(conn, name)
            tables.append({
                "name": name,
                "columns": columns,
                "total": conn.execute(f"SELECT COUNT(*) FROM {_quote(name)}").fetchone()[0],
                **views.get(name, {"filter_columns": [], "navigation_column": None}),
            })
        return tables


def has_table_navigation(db: str) -> bool:
    with db_connection(db) as conn:
        return any(view["navigation_column"] for view in _read_views(conn).values())


def create_table(db: str, name: str) -> str:
    name = _new_name(name)
    with db_connection(db) as conn:
        conn.execute(f"CREATE TABLE {_quote(name)} (id INTEGER PRIMARY KEY AUTOINCREMENT)")
    return name


def add_column(db: str, table: str, name: str, column_type: str) -> None:
    name = _new_name(name)
    if column_type not in _COLUMN_TYPES:
        raise ValueError("Column type must be TEXT, INTEGER or REAL.")
    with db_connection(db) as conn:
        _table_schema(conn, table)
        if table == "chunks":
            raise ValueError("Use the chunk editor to change chunks. Its schema is managed by KoreRAG.")
        conn.execute(f"ALTER TABLE {_quote(table)} ADD COLUMN {_quote(name)} {column_type}")


def drop_column(db: str, table: str, name: str) -> None:
    with db_connection(db) as conn:
        columns = _table_schema(conn, table)
        if table.casefold() == "chunks":
            raise ValueError("The chunks schema is managed by KoreRAG. Its columns cannot be removed.")
        column = next((column for column in columns if column["name"] == name), None)
        if column is None:
            raise ValueError("Unknown column.")
        if column["pk"]:
            raise ValueError("Primary-key columns cannot be removed.")
        if len(columns) == 1:
            raise ValueError("The last column of a table cannot be removed.")
        view = _read_views(conn).get(table)
        conn.execute("SAVEPOINT remove_column")
        conn.execute(f"ALTER TABLE {_quote(table)} DROP COLUMN {_quote(name)}")
        if view is not None:
            conn.execute(
                f"UPDATE {_VIEWS_TABLE} SET filter_columns=?, navigation_column=? WHERE table_name=?",
                (
                    json.dumps([column for column in view["filter_columns"] if column != name]),
                    None if view["navigation_column"] == name else view["navigation_column"],
                    table,
                ),
            )
        conn.execute("RELEASE SAVEPOINT remove_column")


def configure_table(db: str, table: str, filter_columns: list[str], navigation_column: str) -> None:
    with db_connection(db) as conn:
        columns = {
            column["name"] for column in _table_schema(conn, table)
            if column["hidden"] == 0 and column["type"].upper() != "BLOB"
        }
        if not set(filter_columns).issubset(columns) or (navigation_column and navigation_column not in columns):
            raise ValueError("Select existing, non-binary columns for filters and navigation.")
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {_VIEWS_TABLE} "
            "(table_name TEXT PRIMARY KEY, filter_columns TEXT NOT NULL, navigation_column TEXT)",
        )
        conn.execute(
            f"INSERT INTO {_VIEWS_TABLE} VALUES (?, ?, ?) ON CONFLICT(table_name) DO UPDATE SET "
            "filter_columns=excluded.filter_columns, navigation_column=excluded.navigation_column",
            (table, json.dumps(list(dict.fromkeys(filter_columns))), navigation_column or None),
        )


def browse_table(db: str, table: str, filters: dict[str, str], offset: int = 0) -> dict[str, Any]:
    if offset < 0:
        raise ValueError("Offset cannot be negative.")
    with db_connection(db) as conn:
        columns = _table_schema(conn, table)
        view = _read_views(conn).get(table, {"filter_columns": [], "navigation_column": None})
        names = {
            column["name"] for column in columns
            if not column["hidden"] and column["type"].upper() != "BLOB"
        }
        configured = set(view["filter_columns"])
        if view["navigation_column"]:
            configured.add(view["navigation_column"])
        config_warning = None
        if not configured.issubset(names):
            config_warning = "The table schema changed. Save new filter and navigation settings."
            view = {
                "filter_columns": [name for name in view["filter_columns"] if name in names],
                "navigation_column": view["navigation_column"] if view["navigation_column"] in names else None,
            }
        allowed = configured & names
        if not set(filters).issubset(allowed):
            raise ValueError("Filtering is only available on configured columns.")
        clauses, values = [], []
        for name, value in filters.items():
            if value == "":
                continue
            clauses.append(f"{_quote(name)} = ?")
            values.append(value)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        primary_columns = [column for column in columns if column["pk"]]
        primary = [column["name"] for column in primary_columns]
        order = primary or [columns[0]["name"]]
        rows = [
            {key: "[binary]" if isinstance(value, bytes) else value for key, value in dict(row).items()}
            for row in conn.execute(
                f"SELECT * FROM {_quote(table)}{where} ORDER BY {', '.join(map(_quote, order))} LIMIT 100 OFFSET ?",
                [*values, offset],
            )
        ]
        choices = {}
        for name in allowed:
            choices[name] = [dict(row) for row in conn.execute(
                f"SELECT {_quote(name)} AS value, COUNT(*) AS total FROM {_quote(table)} "
                f"WHERE {_quote(name)} IS NOT NULL AND {_quote(name)} != '' "
                f"GROUP BY {_quote(name)} ORDER BY {_quote(name)} LIMIT 200",
            )]
        editable_columns = [
            column for column in columns
            if not column["hidden"] and not column["pk"] and column["type"].upper() in _COLUMN_TYPES
        ]
        return {
            "table": table, "columns": columns, "rows": rows, "choices": choices,
            "primary_key": primary[0] if len(primary) == 1 else None,
            "editable": table != "chunks" and len(primary) == 1,
            "can_insert": table != "chunks" and len(primary) == 1 and primary_columns[0]["type"].upper() == "INTEGER",
            "editable_columns": editable_columns,
            "config_warning": config_warning,
            "total": conn.execute(f"SELECT COUNT(*) FROM {_quote(table)}{where}", values).fetchone()[0],
            "offset": offset, "limit": 100, "filters": filters, **view,
        }


def save_row(db: str, table: str, fields: dict[str, str], key: str | None = None) -> None:
    with db_connection(db) as conn:
        columns = _table_schema(conn, table)
        primary = [column for column in columns if column["pk"]]
        if table == "chunks" or len(primary) != 1:
            raise ValueError("Row editing requires a single primary key. Use the chunk editor for chunks.")
        writable = {
            column["name"]: column for column in columns
            if not column["hidden"] and not column["pk"] and column["type"].upper() in _COLUMN_TYPES
        }
        if not set(fields).issubset(writable):
            raise ValueError("Unknown or non-editable column.")
        values: dict[str, Any] = {}
        for name, value in fields.items():
            kind = writable[name]["type"].upper()
            try:
                if kind == "TEXT":
                    values[name] = value
                elif value == "":
                    values[name] = None
                else:
                    values[name] = int(value) if kind == "INTEGER" else float(value)
                if kind == "INTEGER" and values[name] is not None and not -(2**63) <= values[name] < 2**63:
                    raise ValueError("Integer is outside SQLite's supported range.")
                if kind == "REAL" and values[name] is not None and not math.isfinite(values[name]):
                    raise ValueError("Non-finite numbers cannot be stored.")
            except ValueError as exc:
                raise ValueError(f"{name} must contain a valid {kind.lower()} value.") from exc
        pk = primary[0]
        if key is None:
            if pk["type"].upper() != "INTEGER":
                raise ValueError("New rows require an automatically generated INTEGER primary key.")
            if values:
                conn.execute(
                    f"INSERT INTO {_quote(table)} ({', '.join(map(_quote, values))}) "
                    f"VALUES ({', '.join('?' for _ in values)})", list(values.values()),
                )
            else:
                conn.execute(f"INSERT INTO {_quote(table)} DEFAULT VALUES")
        else:
            if not conn.execute(
                f"SELECT 1 FROM {_quote(table)} WHERE {_quote(pk['name'])}=?", (key,),
            ).fetchone():
                raise ValueError("Row no longer exists.")
            if not values:
                raise ValueError("No editable values were provided.")
            conn.execute(
                f"UPDATE {_quote(table)} SET {', '.join(_quote(name) + '=?' for name in values)} "
                f"WHERE {_quote(pk['name'])}=?", [*values.values(), key],
            )
