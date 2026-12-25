"""Portable KoreLibrary databases and transfers between existing catalogs."""
import json
import os
import re
import shutil
import sqlite3
import tempfile
import zlib
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, PositiveInt
from starlette.background import BackgroundTask

from app import database as db
from app.metadata import normalize_metadata
from app import quality

router = APIRouter(prefix="/api/catalogs")


class Transfer(BaseModel):
    destination: str = Field(min_length=1)
    action: Literal["copy", "move"]
    ids: list[PositiveInt] = Field(min_length=1)


@contextmanager
def _errors():
    try:
        yield
    except db.DuplicateEdition as exc:
        raise HTTPException(409, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, zlib.error) as exc:
        raise HTTPException(400, str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "Duplicate source or invalid book. No changes were made.") from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(500, f"Collection operation failed: {exc}") from exc


def _describe(conn, label, description):
    if not label.strip() or len(label) > 120 or len(description) > 1000:
        raise ValueError("Enter a name (1-120 characters) and a description of at most 1000 characters.")
    conn.execute("""CREATE TABLE IF NOT EXISTS collection_info (
        id INTEGER PRIMARY KEY CHECK(id=1), label TEXT NOT NULL, description TEXT NOT NULL)""")
    conn.execute("INSERT OR REPLACE INTO collection_info VALUES(1,?,?)", (label.strip(), description.strip()))


def overview():
    catalogs = db.list_catalogs()
    for item in catalogs:
        with db.db_connection(item["id"]) as conn:
            counts = conn.execute("""SELECT count(*) AS books,
                count(DISTINCT nullif(trim(author),'') COLLATE NOCASE) AS authors,
                count(DISTINCT nullif(trim(genre),'') COLLATE NOCASE) AS genres,
                coalesce(sum(word_count),0) AS words FROM books""").fetchone()
            item.update(dict(counts))
            item["size"] = conn.execute("SELECT page_count * page_size FROM pragma_page_count, pragma_page_size").fetchone()[0]
            item["filename"] = Path(item["path"]).name
    quality.summaries(catalogs)
    return catalogs


def inventory(catalog):
    with db.db_connection(catalog) as conn:
        return conn.execute("SELECT id,title,author,genre,year FROM books ORDER BY title COLLATE NOCASE,id").fetchall()


@router.get("/{catalog}/quality")
def health_report(catalog: str):
    with _errors():
        report = quality.scan(catalog)
        books = [{k: v for k, v in book.items() if k not in ("digest", "fingerprint")}
                 for book in report["books"]]
        return {**report, "books": books}


def _insert(conn, row, *, preserve_id=False):
    columns = db._BOOK_COLS_WITH_BODY if preserve_id else db._BOOK_COLS_WITH_BODY[1:]
    values = {key: row[key] for key in columns}
    if not isinstance(row["title"], str) or not row["title"].strip():
        raise ValueError("A book is missing its title.")
    body = db._decompress(row["body"])
    if isinstance(row["body"], str):
        values["body"] = db._compress(body)
    raw = row["metadata"] if "metadata" in row.keys() else "{}"
    if not isinstance(raw, str):
        raise ValueError("Invalid book metadata.")
    values["metadata"] = json.dumps(normalize_metadata(json.loads(raw)))
    values["edition_id"] = db.edition_id(row["source"], row["source_id"])
    if not preserve_id:
        db.check_edition(conn, values["edition_id"])
    columns = tuple(values)
    cur = conn.execute(f"INSERT INTO books ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                       tuple(values.values()))
    db._fts_insert(conn, cur.lastrowid, row["title"], row["author"] or "", body or "")
    return cur.lastrowid, body or ""


def _import_books(path, dest):
    # Only copy known columns; never install uploaded schema, triggers or search indexes.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("PRAGMA trusted_schema=OFF")
        source.execute("PRAGMA query_only=ON")
        try:
            tables = {r["name"] for r in source.execute("PRAGMA table_list") if r["type"] == "table"}
            if "books" not in tables or source.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Not a healthy KoreLibrary database.")
            metadata = None
            if "collection_info" in tables:
                metadata = source.execute("SELECT label, description FROM collection_info WHERE id=1").fetchone()
            types = {"body": (bytes, str), "id": int, "year": int, "word_count": int}
            columns = (*db._BOOK_COLS_WITH_BODY, db.metadata_column(source))
            for row in source.execute("SELECT " + ", ".join(columns) + " FROM books"):
                for key in db._BOOK_COLS_WITH_BODY:
                    if row[key] is None:
                        continue
                    if not isinstance(row[key], types.get(key, str)):
                        raise ValueError(f"Invalid book field: {key}")
                if not row["id"] or row["id"] < 1:
                    raise ValueError("Invalid book ID.")
                _insert(dest, row, preserve_id=True)
        except sqlite3.IntegrityError as exc:
            raise ValueError("Invalid or duplicate book records in the uploaded database.") from exc
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"Invalid KoreLibrary database: {exc}") from exc
        if metadata and not all(isinstance(field, str) for field in metadata):
            raise ValueError("Invalid collection details.")
        return metadata or ("", "")


@router.post("", status_code=201)
def create_collection(label: str = Form(""), description: str = Form(""), file: UploadFile | None = None):
    with _errors(), tempfile.TemporaryDirectory(dir=db.DATA_DIR) as folder:
        staged = Path(folder) / "new.sqlite"
        with closing(sqlite3.connect(staged)) as conn, conn:
            db._ensure_schema(conn)
            if file:
                uploaded = Path(folder) / "input.sqlite"
                with uploaded.open("wb") as output:
                    shutil.copyfileobj(file.file, output)
                name, details = _import_books(uploaded, conn)
                label = label.strip() or name or Path(file.filename or "").stem
                description = description.strip() or details
            _describe(conn, label, description)
        key = re.sub("[^a-z0-9]+", "-", label.lower()).strip("-")
        if not key or re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", key):
            raise ValueError("Choose a database name containing letters A-Z or numbers, not a reserved device name.")
        with db._connections_lock:
            if key == db._DB_PATH.stem.lower() or any(cat["id"] == key for cat in db.list_catalogs()):
                raise HTTPException(409, "Database name already in use. Choose another name.")
            # Publish only after the entire import commits, without replacing an existing file.
            os.link(staged, db.DATA_DIR / f"{key}.db")
        return {"id": key}


@router.patch("/{catalog}")
def edit_collection(catalog: str, label: str = Form(...), description: str = Form("")):
    with _errors():
        info = db._catalog_info(catalog)
        db._assert_catalog_writable(catalog)
        with db.db_connection(catalog) as conn:
            _describe(conn, label, description)
        return {"id": info["id"]}


@router.get("/{catalog}/export")
def export_collection(catalog: str):
    with _errors():
        info = db._catalog_info(catalog)
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as temp:
            path = Path(temp.name)
        try:
            with db.db_connection(catalog) as source, closing(sqlite3.connect(path)) as dest:
                source.backup(dest)
                dest.execute("PRAGMA journal_mode=DELETE")
                dest.execute("DROP TABLE IF EXISTS recycle_bin")
                dest.execute("VACUUM")
            return FileResponse(path, filename=f"{info['id']}.db", media_type="application/vnd.sqlite3",
                                background=BackgroundTask(path.unlink))
        except (OSError, sqlite3.Error):
            path.unlink(missing_ok=True)
            raise


@router.post("/{catalog}/transfer")
def transfer(catalog: str, request: Transfer):
    with _errors():
        ids = transfer_books(catalog, request.destination, request.ids, move=request.action == "move")
        return {"id": db._normalize_catalog_id(catalog), "count": len(ids)}


def transfer_books(catalog, destination, ids, *, move):
    with db._connections_lock:
        src = db._catalog_info(catalog)
        dest = db._catalog_info(destination)
        if src["path"].samefile(dest["path"]):
            raise ValueError("Choose a different destination.")
        if dest["read_only"] or (move and src["read_only"]):
            raise ValueError("Cannot modify a read-only collection.")
        transferred = []
        with closing(sqlite3.connect(dest["path"].as_uri() + "?mode=rw", uri=True)) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("ATTACH DATABASE ? AS origin", (src["path"].as_uri() + ("?mode=rw" if move else "?mode=ro"),))
            reading = move and db.attach_reading(conn)
            if move:
                conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("BEGIN IMMEDIATE" if move else "BEGIN")
            for key in dict.fromkeys(ids):
                row = conn.execute("SELECT * FROM origin.books WHERE id=?", (key,)).fetchone()
                if not row:
                    raise LookupError(f"Book {key} no longer exists. Refresh the collection.")
                if conn.execute("""SELECT 1 FROM main.books WHERE title=? AND author IS ?
                                   AND body IS ? AND source IS ? AND source_id IS ?""",
                                (row["title"], row["author"], row["body"], row["source"], row["source_id"])).fetchone():
                    raise db.DuplicateEdition(f"Already present: {row['title']}. No books transferred.")
                new_id, body = _insert(conn, row)
                transferred.append(new_id)
                if move:
                    if reading:
                        conn.execute("UPDATE reader.locations SET book=? WHERE book=?",
                                     (db.make_book_ref(dest["id"], new_id), db.make_book_ref(src["id"], key)))
                    conn.execute("""INSERT INTO origin.books_fts(books_fts,rowid,title,author,body)
                                    VALUES ('delete',?,?,?,?)""", (key, row["title"], row["author"] or "", body))
                    conn.execute("DELETE FROM origin.books WHERE id=?", (key,))
        return transferred
