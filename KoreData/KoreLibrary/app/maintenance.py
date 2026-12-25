"""Reversible collection operations. Private snapshots are separate from portable exports."""
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException, Request
from pydantic import BaseModel, PositiveInt

from app import catalogs, database as db


class Operation(BaseModel):
    action: Literal["backup", "archive", "delete", "rebuild", "optimise", "restore", "purge"]
    book: PositiveInt | None = None
    confirm: str = ""


class Restore(BaseModel):
    destination: str


def _bin(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='recycle_bin'").fetchone():
        return []
    return conn.execute("SELECT id,title,author,deleted_at FROM recycle_bin ORDER BY deleted_at DESC").fetchall()


def _recycle(info, book, purge):
    if book is None:
        raise ValueError("Select a deleted book.")
    with closing(sqlite3.connect(info["path"])) as conn, conn:
        conn.row_factory = sqlite3.Row
        reading = purge and db.attach_reading(conn)
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='recycle_bin'").fetchone():
            raise HTTPException(404, "Recycle bin is empty.")
        row = conn.execute("SELECT * FROM recycle_bin WHERE id=?", (book,)).fetchone()
        if row is None:
            raise HTTPException(404, "Deleted book not found.")
        if not purge:
            db.check_edition(conn, db.edition_id(row["source"], row["source_id"]))
            catalogs._insert(conn, row, preserve_id=True)
        elif reading:
            conn.execute("DELETE FROM reader.locations WHERE book=?", (db.make_book_ref(info["id"], book),))
        conn.execute("DELETE FROM recycle_bin WHERE id=?", (book,))


def _rebuild(conn):
    # Contentless FTS5 cannot rebuild itself from the compressed source column.
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("DROP TABLE IF EXISTS books_fts")
    db.create_fts(conn)
    for key, title, author, body in conn.execute("SELECT id,title,author,body FROM books"):
        db._fts_insert(conn, key, title or "", author or "", db._decompress(body) or "")
    conn.execute("INSERT INTO books_fts(books_fts) VALUES ('integrity-check')")


def _snapshots():
    for path in sorted((db.DATA_DIR / "snapshots").glob("*.sqlite"), reverse=True):
        match = re.fullmatch(r"(\d{8}T\d{6})\.([a-z0-9_-]+)\.(archive|backup|delete)\.[a-f0-9]{32}\.sqlite", path.name)
        if match and path.is_file() and not path.is_symlink():
            stamp, catalog, kind = match.groups()
            yield {"name": path.name, "catalog": catalog, "kind": kind, "size": path.stat().st_size,
                   "date": f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]} {stamp[9:11]}:{stamp[11:13]}:{stamp[13:]}"}


def _snapshot_path(name):
    if not any(item["name"] == name for item in _snapshots()):
        raise HTTPException(404, "Snapshot not found.")
    return db.DATA_DIR / "snapshots" / name


def _check(conn):
    if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("Database check failed.")
    conn.execute("SELECT id,title,body FROM books LIMIT 1")


def _backup(catalog, kind):
    folder = db.DATA_DIR / "snapshots"
    folder.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    snapshot = folder / f"{stamp}.{catalog}.{kind}.{uuid4().hex}.sqlite"
    staged = snapshot.with_suffix(".partial")
    try:
        with db.db_connection(catalog) as source, closing(sqlite3.connect(staged)) as dest, dest:
            source.backup(dest)
            dest.execute("PRAGMA journal_mode=DELETE")
            if db.attach_reading(dest):
                dest.execute("""CREATE TABLE saved_locations AS SELECT * FROM reader.locations
                                WHERE book GLOB ?""", (catalog + ":*",))
            _check(dest)
        staged.replace(snapshot)
    finally:
        staged.unlink(missing_ok=True)
    return snapshot.name


def _remove(info):
    path = info["path"]
    cached = db._connections.pop(path, None)
    if cached is not None:
        cached.close()
    # Keep the file recoverable until the reading database commits.
    retired = path.with_suffix(f".{uuid4().hex}.retired")
    try:
        with db.reading_db() as (reader, _):
            reader.execute("DELETE FROM locations WHERE book GLOB ?", (info["id"] + ":*",))
            path.rename(retired)
    except Exception:
        if retired.exists():
            retired.rename(path)
        raise
    retired.unlink()


def _restore(name, destination):
    snapshot = _snapshot_path(name)
    if not re.fullmatch("[a-z0-9_-]{1,120}", destination) or re.fullmatch("con|prn|aux|nul|com[0-9]|lpt[0-9]", destination):
        raise ValueError("Use a new collection ID with lowercase letters, numbers, underscores or hyphens.")
    target = db._catalog_info(destination, create=True)
    if target["source"] != "user" or target["path"].exists():
        raise HTTPException(409, "Choose an unused collection ID. Existing databases cannot be replaced.")
    staged = db.DATA_DIR / f".{uuid4().hex}.partial"
    published = False
    try:
        with db.reading_db() as (reader, _):
            with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as source, \
                    closing(sqlite3.connect(staged)) as dest:
                source.backup(dest)
                dest.row_factory = sqlite3.Row
                _check(dest)
                db._ensure_schema(dest)
                if dest.execute("SELECT 1 FROM sqlite_master WHERE name='saved_locations'").fetchone():
                    allowed = {r[1] for r in reader.execute("PRAGMA table_info(locations)")} - {"id"}
                    columns = [r[1] for r in dest.execute("PRAGMA table_info(saved_locations)") if r[1] in allowed]
                    fields = ",".join(columns)
                    placeholders = ",".join("?" for _ in columns)
                    for row in dest.execute("SELECT * FROM saved_locations WHERE label IS NOT NULL ORDER BY id"):
                        values = dict(row)
                        values["book"] = db.make_book_ref(destination, db.parse_book_ref(values["book"])[1])
                        reader.execute(f"INSERT INTO locations ({fields}) VALUES ({placeholders})",
                                       tuple(values[key] for key in columns))
                    dest.execute("DROP TABLE saved_locations")
                dest.commit()
                dest.execute("VACUUM")
            os.link(staged, target["path"])
            published = True
    except Exception:
        if published:
            target["path"].unlink()
        raise
    finally:
        staged.unlink(missing_ok=True)


def register_maintenance(app, templates):
    @app.get("/ui/library/maintenance", include_in_schema=False)
    def maintenance(request: Request, catalog: str = ""):
        with catalogs._errors(), db._connections_lock:
            key = db._normalize_catalog_id(catalog)
            current = next((item for item in db.list_catalogs() if item["id"] == key), None)
            if not current:
                raise HTTPException(404, "Collection not found.")
            with db.db_connection(key) as conn:
                deleted = _bin(conn)
            return templates.TemplateResponse(request, "library_maintenance.html", {
                "current": current, "deleted": deleted, "snapshots": list(_snapshots()),
            })

    @app.post("/api/catalogs/{catalog}/maintenance")
    def maintain(catalog: str, operation: Operation):
        with catalogs._errors(), db._connections_lock:
            info = db._catalog_info(catalog)
            key, action = info["id"], operation.action
            db._assert_catalog_writable(key)
            if action in ("archive", "delete"):
                if info["source"] != "user" or info["path"].parent != db.DATA_DIR.resolve() or \
                        info["path"].stem.lower() != key or info["path"].stat().st_nlink != 1:
                    raise ValueError("Only standalone user collections can be archived or deleted.")
                if operation.confirm != key:
                    raise ValueError("Confirm the collection ID.")
                name = _backup(key, action)
                _remove(info)
                return {"id": db._DEFAULT_CATALOG, "snapshot": name}
            if action == "backup":
                return {"id": key, "snapshot": _backup(key, action)}
            if action in ("restore", "purge"):
                _recycle(info, operation.book, action == "purge")
            else:
                with db.db_connection(key) as conn:
                    if action == "rebuild":
                        _rebuild(conn)
                    else:
                        conn.execute("INSERT INTO books_fts(books_fts) VALUES ('optimize')")
                        conn.commit()
                        conn.execute("PRAGMA optimize")
                        conn.execute("VACUUM")
            return {"id": key}

    @app.post("/api/snapshots/{name}/restore")
    def restore(name: str, request: Restore):
        with catalogs._errors(), db._connections_lock:
            _restore(name, request.destination)
            return {"id": request.destination}

    @app.delete("/api/snapshots/{name}")
    def forget(name: str):
        with catalogs._errors(), db._connections_lock:
            _snapshot_path(name).unlink()
            return {"deleted": True}
