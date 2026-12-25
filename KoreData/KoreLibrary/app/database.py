# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# SQLite database layer for KoreLibrary.
#
# Schema:
#   books  -- book catalog entries with FTS5 full-text search across title and author
#
# Supports catalog:id format (e.g. "openlibrary:OL12345W") for cross-catalog deduplication.
#
# Related modules:
#   - app/server.py    -- catalog read/write and search operations
#   - CommonCode/dbutil.py  -- fts_build_query
# MARK: FUNCTIONS
# Function inventory:
# - _now: Implements the  now operation for this module.
# - _normalize_catalog_id: Implements the  normalize catalog id operation for this module.
# - make_book_ref: Implements the make book ref operation for this module.
# - parse_book_ref: Parses book ref for this module.
# - _bundled_catalog_map: Implements the  bundled catalog map operation for this module.
# - _user_catalog_map: Implements the  user catalog map operation for this module.
# - list_catalogs: Lists catalogs for this module.
# - _catalog_info: Implements the  catalog info operation for this module.
# - _selected_catalog_ids: Implements the  selected catalog ids operation for this module.
# - get_db_path: Returns db path for this module.
# - db_connection: Implements the db connection operation for this module.
# - _ensure_schema: Implements the  ensure schema operation for this module.
# - init_db: Implements the init db operation for this module.
# - _strip_page_markers: Implements the  strip page markers operation for this module.
# - _make_body_snippet: Implements the  make body snippet operation for this module.
# - _fts_delete: Implements the  fts delete operation for this module.
# - _fts_insert: Implements the  fts insert operation for this module.
# - _row_to_dict: Implements the  row to dict operation for this module.
# - list_writable_catalogs: Lists writable catalogs for this module.
# - _assert_catalog_writable: Implements the  assert catalog writable operation for this module.
# - _merge_catalog_rows: Implements the  merge catalog rows operation for this module.
# - add_book: Implements the add book operation for this module.
# - get_book: Returns book for this module.
# - get_book_chunk: Returns book chunk for this module.
# - update_book_body: Updates book body for this module.
# - list_books: Lists books for this module.
# - update_book: Updates book for this module.
# - delete_book: Deletes book for this module.
# - move_book: Implements the move book operation for this module.
# - search_books: Implements the search books operation for this module.
# - _build_meta_filters: Implements the  build meta filters operation for this module.
# - get_status: Returns status for this module.
# - title_exists: Implements the title exists operation for this module.
# ====================================================================================================
import codecs
import json
import re
import sqlite3
import threading
import zlib
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from KoreCommon.compress import compress as _compress, decompress as _decompress
from KoreCommon.sqlite_migrations import SQLiteMigration, apply_sqlite_migrations
from app.config import cfg
from app.books import edition_key, import_problem
from app.metadata import normalize_language, normalize_metadata, publication_year, validate_year
from dbutil import fts_build_query, compute_word_count as _compute_word_count
from app import passages


DATA_DIR = Path(cfg["data_dir"])
_DB_PATH = DATA_DIR / "library.db"
_BUNDLED_CATALOGS_DIR = Path(__file__).resolve().parents[1] / "catalogs"
_DEFAULT_CATALOG = str(cfg.get("default_catalog", "local") or "local").strip() or "local"
_CATALOG_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_connections: dict[Path, sqlite3.Connection] = {}
_connections_lock = threading.RLock()

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_catalog_id(catalog: Optional[str]) -> str:
    value = (catalog or _DEFAULT_CATALOG).strip().lower() or _DEFAULT_CATALOG
    if not _CATALOG_ID_RE.fullmatch(value):
        raise ValueError(f"Invalid catalog id: {catalog!r}")
    return value


def make_book_ref(catalog: str, book_id: int) -> str:
    return f"{_normalize_catalog_id(catalog)}:{int(book_id)}"


def parse_book_ref(book_ref: str | int, catalog: Optional[str] = None) -> tuple[str, int]:
    if isinstance(book_ref, int):
        return _normalize_catalog_id(catalog), int(book_ref)
    text = str(book_ref).strip()
    if ":" in text and catalog is None:
        cat, local_id = text.split(":", 1)
        return _normalize_catalog_id(cat), int(local_id)
    return _normalize_catalog_id(catalog), int(text)


def _bundled_catalog_map() -> dict[str, Path]:
    if not _BUNDLED_CATALOGS_DIR.exists():
        return {}
    result: dict[str, Path] = {}
    for path in _BUNDLED_CATALOGS_DIR.glob("*.db"):
        catalog = _normalize_catalog_id(path.stem)
        result[catalog] = path.resolve()
    return result


def _user_catalog_map() -> dict[str, Path]:
    if not DATA_DIR.exists():
        return {}
    _default_filename = _DB_PATH.name.lower()
    result: dict[str, Path] = {}
    for path in DATA_DIR.glob("*.db"):
        if path.name.lower() == _default_filename:
            continue
        if not _CATALOG_ID_RE.fullmatch(path.stem.lower()):
            continue  # skip files with invalid catalog-id names (dots, spaces, etc.)
        catalog = _normalize_catalog_id(path.stem)
        result[catalog] = path.resolve()
    return result


def list_catalogs() -> list[dict]:
    catalogs: list[dict] = [
        {
            "id": _DEFAULT_CATALOG,
            "label": "Local Library",
            "path": str(_DB_PATH.resolve()),
            "read_only": False,
            "source": "local",
            "enabled": True,
        }
    ]
    user_catalogs = _user_catalog_map()
    bundled_catalogs = _bundled_catalog_map()
    for catalog, path in sorted(user_catalogs.items()):
        if catalog == _DEFAULT_CATALOG:
            continue
        catalogs.append({
            "id": catalog,
            "label": catalog.replace("_", " ").replace("-", " ").title(),
            "path": str(path),
            "read_only": False,
            "source": "user",
            "enabled": True,
        })
    for catalog, path in sorted(bundled_catalogs.items()):
        if catalog == _DEFAULT_CATALOG or catalog in user_catalogs:
            continue
        catalogs.append({
            "id": catalog,
            "label": catalog.replace("_", " ").replace("-", " ").title(),
            "path": str(path),
            "read_only": True,
            "source": "bundled",
            "enabled": True,
        })
    for item in catalogs:
        item["description"] = ""
        if Path(item["path"]).is_file():
            with db_connection(item["id"]) as conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection_info'").fetchone():
                    row = conn.execute("SELECT label, description FROM collection_info WHERE id=1").fetchone()
                    if row:
                        item.update(label=row[0], description=row[1])
    return catalogs


def _catalog_info(catalog: Optional[str], create: bool = False) -> dict:
    catalog_id = _normalize_catalog_id(catalog)
    if catalog_id == _DB_PATH.stem.lower() and catalog_id != _DEFAULT_CATALOG:
        raise ValueError("The library database name is reserved")
    if catalog_id == _DEFAULT_CATALOG:
        return {
            "id": catalog_id,
            "path": _DB_PATH.resolve(),
            "read_only": False,
            "source": "local",
        }

    user_catalogs = _user_catalog_map()
    if catalog_id in user_catalogs:
        return {
            "id": catalog_id,
            "path": user_catalogs[catalog_id],
            "read_only": False,
            "source": "user",
        }

    bundled_catalogs = _bundled_catalog_map()
    if catalog_id in bundled_catalogs:
        return {
            "id": catalog_id,
            "path": bundled_catalogs[catalog_id],
            "read_only": True,
            "source": "bundled",
        }

    if create:
        return {
            "id": catalog_id,
            "path": (DATA_DIR / f"{catalog_id}.db").resolve(),
            "read_only": False,
            "source": "user",
        }

    raise ValueError(f"Unknown catalog: {catalog_id}")


def _selected_catalog_ids(catalog: Optional[str] = None, catalogs: Optional[list[str]] = None) -> list[str]:
    if catalogs:
        seen: set[str] = set()
        ordered: list[str] = []
        for value in catalogs:
            normalized = _normalize_catalog_id(value)
            if normalized not in seen:
                _catalog_info(normalized)
                seen.add(normalized)
                ordered.append(normalized)
        return ordered
    if catalog:
        normalized = _normalize_catalog_id(catalog)
        _catalog_info(normalized)
        return [normalized]
    return [item["id"] for item in list_catalogs() if item.get("enabled", True)]


def get_db_path(catalog: Optional[str] = None, create: bool = False) -> Path:
    info = _catalog_info(catalog, create=create)
    path = Path(info["path"])
    if not info["read_only"]:
        path.parent.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def db_connection(catalog: Optional[str] = None, create: bool = False):
    with _connections_lock:
        db_path = get_db_path(catalog, create=create)
        conn = _connections.get(db_path)
        if conn is None:
            conn = sqlite3.connect(str(db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA foreign_keys = ON")
            _connections[db_path] = conn
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def _migrate_legacy_schema(conn: sqlite3.Connection) -> None:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS books (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                title       TEXT    NOT NULL,
                author      TEXT,
                year        INTEGER,
                language    TEXT,
                genre       TEXT,
                notes       TEXT,
                source      TEXT,
                source_id   TEXT,
                word_count  INTEGER,
                body        TEXT,
                added_at    TEXT,
                updated_at  TEXT
            )
        """)
        existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(books)")}
        for name, definition in (
            ("source", "TEXT"),
            ("source_id", "TEXT"),
            ("added_at", "TEXT"),
            ("updated_at", "TEXT"),
        ):
            if name not in existing_cols:
                conn.execute(f"ALTER TABLE books ADD COLUMN {name} {definition}")
        conn.execute("UPDATE books SET added_at = COALESCE(added_at, ?) WHERE added_at IS NULL OR added_at = ''", (_now(),))
        conn.execute("UPDATE books SET updated_at = COALESCE(updated_at, added_at, ?) WHERE updated_at IS NULL OR updated_at = ''", (_now(),))
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_books_source_id ON books(source, source_id) WHERE source_id IS NOT NULL AND source_id != ''")
        # Detect old content-table schema (triggers existed before this migration)
        _has_old_triggers = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND name='books_ai'"
        ).fetchone()[0] > 0

        # Drop old triggers regardless (no-op if already gone)
        for _trg in ("books_ai", "books_ad", "books_au"):
            conn.execute(f"DROP TRIGGER IF EXISTS {_trg}")

        if _has_old_triggers:
            # Migrating from content FTS: rebuild as contentless and compress body
            conn.execute("DROP TABLE IF EXISTS books_fts")

        # FTS: contentless â€” body stored compressed so triggers can't index it.
        # Python CRUD code manages FTS explicitly with plain text.
        create_fts(conn)

        if _has_old_triggers:
            # Compress all text bodies and populate FTS with plain text
            _rows = conn.execute(
                "SELECT id, title, author, body FROM books WHERE body IS NOT NULL"
            ).fetchall()
            for _row in _rows:
                conn.execute("UPDATE books SET body=? WHERE id=?",
                             (_compress(_row["body"]), _row["id"]))
                conn.execute(
                    "INSERT INTO books_fts(rowid, title, author, body) VALUES (?,?,?,?)",
                    (_row["id"], _row["title"] or "", _row["author"] or "", _row["body"] or ""),
                )
            # Index rows with NULL body (title/author still searchable)
            conn.execute("""
                INSERT INTO books_fts(rowid, title, author, body)
                SELECT id, COALESCE(title,''), COALESCE(author,''), ''
                FROM books WHERE body IS NULL
            """)


def edition_id(source, source_id):
    key = edition_key(source, source_id)
    return json.dumps(key) if key else None


def create_fts(conn):
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS books_fts USING fts5(
            title, author, body,
            tokenize='unicode61 remove_diacritics 1',
            content=''
        )
    """)


def _migrate_metadata(conn):
    conn.execute("ALTER TABLE books ADD COLUMN metadata TEXT NOT NULL DEFAULT '{}'")
    conn.execute("ALTER TABLE books ADD COLUMN edition_id TEXT")
    for key, source, source_id in conn.execute("SELECT id, source, source_id FROM books WHERE source_id IS NOT NULL"):
        conn.execute("UPDATE books SET edition_id=? WHERE id=?", (edition_id(source, source_id), key))
    # Old catalogs can already contain multiple URLs for one edition. Keep every copy.
    conn.execute("CREATE INDEX idx_books_edition ON books(edition_id)")


def metadata_column(conn):
    if any(row[1] == "metadata" for row in conn.execute("PRAGMA table_info(books)")):
        return "metadata"
    return "'{}' AS metadata"


def _ensure_schema(conn: sqlite3.Connection) -> None:
    apply_sqlite_migrations(
        conn,
        (SQLiteMigration(1, "adopt current library catalog schema", _migrate_legacy_schema),
         SQLiteMigration(2, "store publication metadata and index editions", _migrate_metadata)),
        database_label="KoreLibrary catalog",
    )


def init_db() -> None:
    if (DATA_DIR / "reading.sqlite3").exists():
        with reading_db():
            pass
    initialized: set[str] = set()
    for catalog in _selected_catalog_ids():
        info = _catalog_info(catalog, create=(catalog == _DEFAULT_CATALOG))
        if info["read_only"]:
            continue
        if catalog in initialized:
            continue
        with db_connection(catalog, create=True) as conn:
            # ATTACH transactions need rollback journals for atomic multi-file commits.
            conn.execute("PRAGMA journal_mode = DELETE")
            _ensure_schema(conn)
        initialized.add(catalog)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _strip_page_markers(text: str) -> str:
    """Remove Gutenberg page-break markers like {1}, {vii}, {ix} etc."""
    return re.sub(r"\{[ivxlcdmIVXLCDM\d]+\}", "", text)


def _body_blocks(blob):
    if isinstance(blob, str):
        yield blob, True
        return
    decoder = codecs.getincrementaldecoder("utf-8")()
    stream = zlib.decompressobj()
    for start in range(0, len(blob), 8192):
        data = blob[start:start + 8192]
        while data:
            chunk = stream.decompress(data, 32768)
            yield decoder.decode(chunk, final=stream.eof), stream.eof
            if stream.eof:
                return
            data = stream.unconsumed_tail
    raise zlib.error("Incomplete book body")


def _make_body_snippet(blob, q: str, context_chars: int = 300) -> Optional[str]:
    """Stop inflating the contentless FTS match once there is enough surrounding text."""
    hit = next(passages.matches(_body_blocks(blob), q, context_chars, whole_words=False), None)
    return hit["snippet"] if hit else None


def _fts_delete(conn: sqlite3.Connection, book_id: int, title: str, author: str, body: str) -> None:
    """Remove a book from the FTS index."""
    conn.execute(
        "INSERT INTO books_fts(books_fts, rowid, title, author, body) VALUES ('delete', ?, ?, ?, ?)",
        (book_id, title, author, body),
    )


def _fts_insert(conn: sqlite3.Connection, book_id: int, title: str, author: str, body: str) -> None:
    """Add or re-add a book to the FTS index."""
    conn.execute(
        "INSERT INTO books_fts(rowid, title, author, body) VALUES (?, ?, ?, ?)",
        (book_id, title, author, body),
    )


_BOOK_COLS = (
    "id", "title", "author", "year", "language", "genre",
    "notes", "source", "source_id", "word_count", "added_at", "updated_at",
)

_BOOK_COLS_WITH_BODY = _BOOK_COLS + ("body",)


def _row_to_dict(row: sqlite3.Row, include_body: bool = False, catalog: Optional[str] = None) -> dict:
    cols = _BOOK_COLS_WITH_BODY if include_body else _BOOK_COLS
    d = {c: row[c] for c in cols}
    d["metadata"] = json.loads(row["metadata"]) if "metadata" in row.keys() else {}
    if include_body:
        d["body"] = _decompress(d.get("body"))
    if catalog is not None:
        d["catalog"] = catalog
        d["route_id"] = make_book_ref(catalog, d["id"])
    return d


def list_writable_catalogs() -> list[str]:
    return [item["id"] for item in list_catalogs() if not item.get("read_only")]


def _assert_catalog_writable(catalog: Optional[str]) -> str:
    info = _catalog_info(catalog, create=True)
    if info["read_only"]:
        raise ValueError(f"Catalog '{info['id']}' is read-only")
    return info["id"]


def _merge_catalog_rows(row_sets: list[list[dict]], limit: int, offset: int) -> list[dict]:
    merged = [book for rows in row_sets for book in rows]
    merged.sort(key=lambda b: (-b["score"], b["title"], b["catalog"], b["id"]))
    return merged[offset: offset + limit]


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------

class DuplicateEdition(ValueError):
    pass


def check_edition(conn, key, excluding=None):
    if key:
        existing = conn.execute("SELECT title FROM books WHERE edition_id=? AND id IS NOT ? LIMIT 1",
                                (key, excluding)).fetchone()
        if existing:
            raise DuplicateEdition(f"Edition already present: {existing[0]}")


def add_imported_book(*, title, body, source, source_id, catalog, **metadata):
    from app.quality import cached_assessment

    problem = import_problem(title, body, source_id)
    if problem:
        raise ValueError(problem)
    _catalog_info(catalog)
    cached_assessment(dict(metadata, title=title, body=_strip_page_markers(body), source=source, source_id=source_id))
    return add_book(title, body, source=source, source_id=source_id, catalog=catalog, **metadata)


def add_book(
    title: str,
    body: Optional[str],
    author: Optional[str] = None,
    year: Optional[int] = None,
    language: Optional[str] = None,
    genre: Optional[str] = None,
    notes: Optional[str] = None,
    source: Optional[str] = None,
    source_id: Optional[str] = None,
    catalog: Optional[str] = None,
    metadata: Optional[dict] = None,
    **_ignored,
) -> dict:
    catalog_id = _assert_catalog_writable(catalog)
    if not title.strip():
        raise ValueError("A book title is required.")
    language = normalize_language(language)
    normalized = normalize_metadata(metadata)
    if year is None and normalized.get("original_date"):
        year = publication_year(normalized["original_date"])
    validate_year(year)
    details = json.dumps(normalized)
    key = edition_id(source, source_id)
    cleaned_body = _strip_page_markers(body) if body else None
    word_count = _compute_word_count(cleaned_body)
    compressed = _compress(cleaned_body)
    now = _now()
    with db_connection(catalog_id, create=True) as conn:
        _ensure_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        check_edition(conn, key)
        cur = conn.execute("""
            INSERT INTO books (title, author, year, language, genre, notes, source, source_id,
                               word_count, body, added_at, updated_at, metadata, edition_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (title, author, year, language, genre, notes, source, source_id,
              word_count, compressed, now, now, details, key))
        book_id = cur.lastrowid
        conn.execute(
            "INSERT INTO books_fts(rowid, title, author, body) VALUES (?, ?, ?, ?)",
            (book_id, title or "", author or "", cleaned_body or ""),
        )
        cols = ", ".join(_BOOK_COLS)
        row = conn.execute(f"SELECT {cols},metadata FROM books WHERE id = ?", (book_id,)).fetchone()
    return _row_to_dict(row, include_body=False, catalog=catalog_id)


def get_book(book_id: str | int, include_body: bool = True, catalog: Optional[str] = None) -> Optional[dict]:
    catalog_id, local_id = parse_book_ref(book_id, catalog=catalog)
    cols = ", ".join(_BOOK_COLS_WITH_BODY if include_body else _BOOK_COLS)
    with db_connection(catalog_id) as conn:
        row = conn.execute(
            f"SELECT {cols},{metadata_column(conn)} FROM books WHERE id = ?", (local_id,)
        ).fetchone()
    return _row_to_dict(row, include_body=include_body, catalog=catalog_id) if row else None


def get_book_chunk(
    book_id: str | int,
    offset_chars: int = 0,
    length_chars: int = 4096,
    catalog: Optional[str] = None,
) -> Optional[dict]:
    """Return a character slice of a book body. Only the slice travels over the wire."""
    catalog_id, local_id = parse_book_ref(book_id, catalog=catalog)
    with db_connection(catalog_id) as conn:
        row = conn.execute(
            "SELECT id, title, author, genre, word_count, body FROM books WHERE id = ?",
            (local_id,),
        ).fetchone()
    if row is None:
        return None
    body         = _decompress(row["body"]) or ""
    offset_chars = max(0, offset_chars)
    length_chars = max(1, length_chars)
    chunk        = body[offset_chars: offset_chars + length_chars]
    next_offset  = offset_chars + length_chars
    total_chars  = len(body)
    return {
        "route_id":     make_book_ref(catalog_id, local_id),
        "title":        row["title"],
        "author":       row["author"],
        "genre":        row["genre"],
        "word_count":   row["word_count"],
        "chunk":        chunk,
        "offset_chars": offset_chars,
        "next_offset":  next_offset if next_offset < total_chars else None,
        "total_chars":  total_chars,
        "has_more":     next_offset < total_chars,
    }


def update_book_body(book_id: str | int, body: str, catalog: Optional[str] = None) -> Optional[dict]:
    catalog_id, local_id = parse_book_ref(book_id, catalog=catalog)
    _assert_catalog_writable(catalog_id)
    cleaned = _strip_page_markers(body) if body else None
    word_count = _compute_word_count(cleaned)
    compressed = _compress(cleaned)
    with db_connection(catalog_id, create=True) as conn:
        _ensure_schema(conn)
        cur_row = conn.execute(
            "SELECT title, author, body FROM books WHERE id = ?", (local_id,)
        ).fetchone()
        if cur_row:
            _fts_delete(conn, local_id, cur_row["title"] or "", cur_row["author"] or "",
                        _decompress(cur_row["body"]) or "")
        conn.execute(
            "UPDATE books SET body = ?, word_count = ?, updated_at = ? WHERE id = ?",
            (compressed, word_count, _now(), local_id),
        )
        if cur_row:
            _fts_insert(conn, local_id, cur_row["title"] or "", cur_row["author"] or "", cleaned or "")
    return get_book(local_id, include_body=False, catalog=catalog_id)


def list_books(
    limit: int = 100,
    offset: int = 0,
    catalog: Optional[str] = None,
    catalogs: Optional[list[str]] = None,
) -> list[dict]:
    cols = ", ".join(_BOOK_COLS)
    result_sets: list[list[dict]] = []
    for catalog_id in _selected_catalog_ids(catalog=catalog, catalogs=catalogs):
        with db_connection(catalog_id) as conn:
            rows = conn.execute(
                f"SELECT {cols},{metadata_column(conn)} FROM books ORDER BY title LIMIT ? OFFSET 0",
                (limit + offset,),
            ).fetchall()
        result_sets.append([_row_to_dict(r, catalog=catalog_id) for r in rows])
    if len(result_sets) == 1:
        return result_sets[0][offset: offset + limit]
    merged = [item for rows in result_sets for item in rows]
    merged.sort(key=lambda item: ((item.get("title") or "").lower(), item.get("catalog") or "", item.get("id") or 0))
    return merged[offset: offset + limit]


def update_book(book_id: str | int, fields: dict, catalog: Optional[str] = None) -> Optional[dict]:
    """Partial update. Only provided keys are written."""
    catalog_id, local_id = parse_book_ref(book_id, catalog=catalog)
    _assert_catalog_writable(catalog_id)
    allowed = {
        "title", "author", "year", "language", "genre",
        "notes", "body", "source", "source_id", "metadata",
    }
    to_set = {k: v for k, v in fields.items() if k in allowed}
    if not to_set:
        return get_book(local_id, include_body=False, catalog=catalog_id)

    if "body" in to_set:
        cleaned_body: Optional[str] = _strip_page_markers(to_set["body"]) if to_set["body"] else None
        to_set["body"] = _compress(cleaned_body)
        to_set["word_count"] = _compute_word_count(cleaned_body)

    fts_affected = bool({"title", "author", "body"} & to_set.keys())
    to_set["updated_at"] = _now()
    if "language" in to_set:
        to_set["language"] = normalize_language(to_set["language"])
    if "year" in to_set:
        validate_year(to_set["year"])

    with db_connection(catalog_id, create=True) as conn:
        _ensure_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT source,source_id,edition_id,metadata FROM books WHERE id=?", (local_id,)).fetchone()
        if not old:
            return None
        if "metadata" in to_set:
            patch = to_set["metadata"]
            merged = {} if patch is None else json.loads(old["metadata"]) | patch
            normalized = normalize_metadata(merged)
            if patch and patch.get("original_date") and normalized.get("original_date") and not to_set.get("year"):
                to_set["year"] = publication_year(normalized["original_date"])
            to_set["metadata"] = json.dumps(normalized)
        if {"source", "source_id"} & to_set.keys():
            key = edition_id(to_set.get("source", old["source"]), to_set.get("source_id", old["source_id"]))
            if key != old["edition_id"]:
                check_edition(conn, key, local_id)
                to_set["edition_id"] = key
        assignments = ", ".join(f"{k} = ?" for k in to_set)
        values = [*to_set.values(), local_id]
        if fts_affected:
            cur_row = conn.execute(
                "SELECT title, author, body FROM books WHERE id = ?", (local_id,)
            ).fetchone()
            if cur_row:
                _fts_delete(conn, local_id, cur_row["title"] or "", cur_row["author"] or "",
                            _decompress(cur_row["body"]) or "")
        conn.execute(f"UPDATE books SET {assignments} WHERE id = ?", values)
        if fts_affected:
            upd_row = conn.execute(
                "SELECT title, author, body FROM books WHERE id = ?", (local_id,)
            ).fetchone()
            if upd_row:
                _fts_insert(conn, local_id, upd_row["title"] or "", upd_row["author"] or "",
                            _decompress(upd_row["body"]) or "")
    return get_book(local_id, include_body=False, catalog=catalog_id)


@contextmanager
def reading_db(book_ref=None):
    """Reading data belongs to this installation, not exported collection files."""
    with _connections_lock:
        book = get_book(book_ref, include_body=False) if book_ref is not None else None
        if book_ref is not None and book is None:
            raise ValueError("Book not found.")
        with closing(sqlite3.connect(DATA_DIR / "reading.sqlite3")) as conn, conn:
            conn.row_factory = sqlite3.Row
            columns = {row["name"]: row for row in conn.execute("PRAGMA table_info(locations)")}
            legacy = bool(columns) and not columns["label"]["notnull"]
            if legacy:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("ALTER TABLE locations RENAME TO legacy_locations")
            if legacy or not columns:
                conn.execute("""CREATE TABLE locations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, book TEXT NOT NULL, label TEXT NOT NULL,
                    block INTEGER NOT NULL, fraction REAL NOT NULL, quote TEXT, text_offset INTEGER,
                    note TEXT, annotation INTEGER NOT NULL DEFAULT 0, updated INTEGER)""")
            if legacy:
                # Only automatic reading positions had a null label.
                names = ",".join(r["name"] for r in conn.execute("PRAGMA table_info(locations)")
                                 if r["name"] in columns)
                conn.execute(f"INSERT INTO locations({names}) SELECT {names} FROM legacy_locations WHERE label IS NOT NULL")
                conn.execute("DROP TABLE legacy_locations")
            yield conn, book["route_id"] if book else None


def attach_reading(conn):
    path = DATA_DIR / "reading.sqlite3"
    if not path.exists():
        return False
    conn.execute("ATTACH DATABASE ? AS reader", (str(path),))
    return True


def delete_book(book_id: str | int, catalog: Optional[str] = None) -> bool:
    """Reserve the original AUTOINCREMENT id and its reading locations until purge."""
    catalog_id, local_id = parse_book_ref(book_id, catalog=catalog)
    with _connections_lock:
        _assert_catalog_writable(catalog_id)
        with db_connection(catalog_id) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT title,author,body FROM books WHERE id=?", (local_id,)).fetchone()
            if not row:
                return False
            cols = ", ".join((*_BOOK_COLS_WITH_BODY, "metadata"))
            conn.execute(f"""CREATE TABLE IF NOT EXISTS recycle_bin AS
                             SELECT {cols}, '' AS deleted_at FROM books WHERE 0""")
            conn.execute(f"""INSERT INTO recycle_bin ({cols},deleted_at)
                             SELECT {cols},? FROM books WHERE id=?""", (_now(), local_id))
            _fts_delete(conn, local_id, row["title"] or "", row["author"] or "",
                        _decompress(row["body"]) or "")
            conn.execute("DELETE FROM books WHERE id=?", (local_id,))
            return True


def move_book(book_id: str | int, dest_catalog: str, src_catalog: Optional[str] = None) -> Optional[dict]:
    """Use the same atomic transfer as multi-select, retaining the single-book API."""
    from app.catalogs import transfer_books

    src_catalog_id, local_id = parse_book_ref(book_id, catalog=src_catalog)
    dest_catalog_id = _normalize_catalog_id(dest_catalog)
    if src_catalog_id == dest_catalog_id:
        return get_book(local_id, include_body=False, catalog=src_catalog_id)

    with _connections_lock:
        try:
            new_id, = transfer_books(src_catalog_id, dest_catalog_id, [local_id], move=True)
        except LookupError:
            return None
        except sqlite3.IntegrityError as exc:
            raise DuplicateEdition("Duplicate source or invalid book. No changes were made.") from exc
        return get_book(new_id, include_body=False, catalog=dest_catalog_id)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def search_books(
    q: Optional[str] = None,
    author: Optional[str] = None,
    title: Optional[str] = None,
    year: Optional[int] = None,
    language: Optional[str] = None,
    genre: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    catalog: Optional[str] = None,
    catalogs: Optional[list[str]] = None,
    fts_scope: str = "all",  # "all": title+author+body; "metadata": title+author only
    subject: Optional[str] = None,
    century: Optional[int] = None,
    base_url: str = "",
) -> list[dict]:
    if limit < 1 or offset < 0 or century == 0:
        raise ValueError("Use a positive limit, non-negative offset and non-zero century.")
    cols = ", ".join(f"b.{c}" for c in _BOOK_COLS)
    result_sets: list[list[dict]] = []
    fts_q = fts_build_query(q) if q else ""
    if q and not fts_q:
        return []
    if fts_scope == "metadata":
        fts_q = "{title author}: (" + fts_q + ")"
    for catalog_id in _selected_catalog_ids(catalog=catalog, catalogs=catalogs):
        filters, params = _build_meta_filters(author, title, year, language, genre, table_prefix="b")
        if century:
            start, end = (century * 100 - 99, century * 100) if century > 0 else (century * 100, century * 100 + 99)
            filters.append("b.year BETWEEN ? AND ?")
            params.extend([start, end])
        with db_connection(catalog_id) as conn:
            metadata = metadata_column(conn)
            if subject:
                if metadata != "metadata":
                    continue
                filters.append("EXISTS (SELECT 1 FROM json_each(b.metadata, '$.subjects') WHERE value = ? COLLATE NOCASE)")
                params.append(subject)
            sql = f"SELECT {cols}, {metadata}, "
            if q:
                # Bound collection-specific BM25 so rare terms in large collections cannot
                # outrank exact titles purely because their local IDF is much larger.
                sql += """CASE WHEN b.title = ? COLLATE NOCASE THEN 3
                               WHEN instr(lower(b.title), lower(?)) THEN 2
                               WHEN instr(lower(b.author), lower(?)) THEN 1 ELSE 0 END
                          + (-bm25(books_fts, 8, 4, 1)) / (1 - bm25(books_fts, 8, 4, 1)) AS score
                          FROM books_fts JOIN books b ON b.id = books_fts.rowid WHERE books_fts MATCH ?"""
                params = [q.strip().strip('"')] * 3 + [fts_q] + params
            else:
                sql += "0 AS score FROM books b WHERE 1=1"
            if filters:
                sql += " AND " + " AND ".join(filters)
            sql += " ORDER BY score DESC, b.title, b.id LIMIT ?"
            rows = conn.execute(sql, [*params, limit + offset])
            result_sets.append([dict(_row_to_dict(row, catalog=catalog_id), score=row["score"], snippet=None)
                                for row in rows])

    page = _merge_catalog_rows(result_sets, limit=limit, offset=offset)
    for book in page:
        book["book_url"] = base_url.rstrip("/") + passages.book_path(book["route_id"])
        if q and fts_scope != "metadata":
            with db_connection(book["catalog"]) as conn:
                row = conn.execute("SELECT body FROM books WHERE id=?", (book["id"],)).fetchone()
            if row and row[0]:
                evidence = next(passages.matches(_body_blocks(row[0]), q), None)
                if evidence:
                    book.update(passages.cite(book, evidence, base_url))
    return page


def _build_meta_filters(
    author, title, year, language, genre, table_prefix: str = ""
) -> tuple[list[str], list]:
    prefix = f"{table_prefix}." if table_prefix else ""
    filters: list[str] = []
    params: list = []
    if author:
        filters.append(f"{prefix}author LIKE ?")
        params.append(f"%{author}%")
    if title:
        filters.append(f"{prefix}title LIKE ?")
        params.append(f"%{title}%")
    if year is not None:
        filters.append(f"{prefix}year = ?")
        params.append(year)
    if language:
        filters.append(f"{prefix}language = ?")
        params.append(language)
    if genre:
        filters.append(f"{prefix}genre LIKE ?")
        params.append(f"%{genre}%")
    return filters, params


def get_status(catalog: Optional[str] = None, catalogs: Optional[list[str]] = None) -> dict:
    total = 0
    words = 0
    no_body = 0
    db_size = 0
    catalog_stats: list[dict] = []
    for catalog_id in _selected_catalog_ids(catalog=catalog, catalogs=catalogs):
        with db_connection(catalog_id) as conn:
            cat_total, cat_words, cat_no_body = conn.execute("""
                SELECT COUNT(*), COALESCE(SUM(word_count), 0),
                       COUNT(*) FILTER (WHERE body IS NULL OR body = '')
                FROM books
            """).fetchone()
        cat_path = get_db_path(catalog_id)
        cat_size = cat_path.stat().st_size if cat_path.exists() else 0
        catalog_stats.append({
            "id":                 catalog_id,
            "db_size_bytes":      cat_size,
            "total_books":        cat_total,
            "total_words":        cat_words,
            "books_without_body": cat_no_body,
        })
        total   += cat_total
        words   += cat_words
        no_body += cat_no_body
        db_size += cat_size
    return {
        "total_books":        total,
        "total_words":        words,
        "books_without_body": no_body,
        "db_size_bytes":      db_size,
        "catalogs":           catalog_stats,
    }


def title_exists(title: str, catalog: Optional[str] = None, catalogs: Optional[list[str]] = None) -> bool:
    for catalog_id in _selected_catalog_ids(catalog=catalog, catalogs=catalogs):
        with db_connection(catalog_id) as conn:
            row = conn.execute(
                "SELECT 1 FROM books WHERE title = ? LIMIT 1",
                (title,),
            ).fetchone()
        if row is not None:
            return True
    return False
