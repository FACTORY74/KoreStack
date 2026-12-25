# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# SQLite database layer for KoreReference.
#
# Schema:
#   articles  -- wiki article content with zlib-compressed body, FTS5 full-text index,
#                backlink resolution, and extracted table data
#
# FTS5 content is kept in sync with every write.  WAL mode is enabled.
# Body content is compressed via KoreCommon.compress.
#
# Related modules:
#   - app/server.py                  -- all read/write operations
#   - app/importers/kiwix.py         -- bulk article import
#   - KoreCommon/compress.py         -- body storage compression
#   - CommonCode/dbutil.py           -- fts_build_query
# MARK: FUNCTIONS
# Function inventory:
# - _body_for_fts: Implements the  body for fts operation for this module.
# - _now: Implements the  now operation for this module.
# - get_db_path: Returns db path for this module.
# - db_connection: Implements the db connection operation for this module.
# - init_db: Implements the init db operation for this module.
# - _word_count: Implements the  word count operation for this module.
# - _parse_json_list: Implements the  parse json list operation for this module.
# - body_to_sections: Implements the body to sections operation for this module.
# - _row_to_dict: Implements the  row to dict operation for this module.
# - get_article_by_title: Returns article by title for this module.
# - get_article_by_id: Returns article by id for this module.
# - resolve_article: Resolves article for this module.
# - list_articles: Lists articles for this module.
# - upsert_article: Implements the upsert article operation for this module.
# - _upsert: Implements the  upsert operation for this module.
# - delete_article: Deletes article for this module.
# - delete_all_articles: Deletes all articles for this module.
# - get_random_article: Returns random article for this module.
# - resolve_links: Resolves links for this module.
# - get_unresolved_link_titles: Returns unresolved link titles for this module.
# - get_links: Returns links for this module.
# - get_backlinks: Returns backlinks for this module.
# - search_articles: Implements the search articles operation for this module.
# - get_status: Returns status for this module.
# ====================================================================================================
import json
import re
import sqlite3
from contextlib import nullcontext
from contextlib import contextmanager
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from KoreCommon.compress import compress as _compress, decompress as _decompress
from KoreCommon.sqlite_migrations import SQLiteMigration, apply_sqlite_migrations
from app.importers.shared import TABLE_OPEN, TABLE_CLOSE, table_to_fts_text
from app.config import cfg
from dbutil import fts_build_query

_TABLE_MARKER_RE = re.compile(rf'{re.escape(TABLE_OPEN)}(.*?){re.escape(TABLE_CLOSE)}', re.DOTALL)
_SIMPLE_Q_RE      = re.compile(r"^[^\s()\",|]+$")
_HEADING_RE       = re.compile(r"^==\s*(.+?)\s*==$")
def _body_for_fts(body: Optional[str]) -> str:
    """Replace <<<TABLE>>>...<<<ENDTABLE>>> blocks with plain cell text for FTS indexing."""
    if not body:
        return ""
    return _TABLE_MARKER_RE.sub(lambda m: table_to_fts_text(m.group(1)), body)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


DATA_DIR = Path(cfg["data_dir"])
_DB_PATH = DATA_DIR / "reference.db"

def get_db_path() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return _DB_PATH


@contextmanager
def db_connection():
    """Open an independent, short-lived SQLite connection.

    WAL permits a reader to retain a consistent committed snapshot while the
    importer writes.  A shared connection guarded by one Python lock defeats
    that property, and previously made every Reference read wait for a crawl.
    """
    conn = sqlite3.connect(
        str(get_db_path()),
        check_same_thread = False,
        timeout           = 30,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

def _migrate_legacy_schema(migration_connection: sqlite3.Connection) -> None:
    with nullcontext(migration_connection) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS articles (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                title       TEXT    NOT NULL,
                redirect_to TEXT,
                summary     TEXT,
                body        TEXT,
                word_count  INTEGER,
                facts       TEXT
            )
        """)
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_articles_title
            ON articles (title)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS links (
                id       INTEGER PRIMARY KEY AUTOINCREMENT,
                from_id  INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
                to_title TEXT    NOT NULL,
                to_id    INTEGER REFERENCES articles(id) ON DELETE SET NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_links_from ON links (from_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_links_to   ON links (to_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_links_to_title ON links (to_title)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_articles_title_lower ON articles (lower(title))")
        # FTS: contentless â€” body is stored compressed so triggers can't index it.
        # Python code in upsert/delete manages FTS explicitly with plain text.
        conn.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
                title, body,
                tokenize='unicode61 remove_diacritics 1',
                content=''
            )
        """)
        # Drop old content-table triggers if they exist from a previous schema
        for _trg in ("articles_ai", "articles_ad", "articles_au"):
            conn.execute(f"DROP TRIGGER IF EXISTS {_trg}")
        # Migrate: compress body for existing uncompressed rows and rebuild FTS
        _need_compress = conn.execute(
            "SELECT COUNT(*) FROM articles WHERE typeof(body)='text' AND body IS NOT NULL"
        ).fetchone()[0]
        if _need_compress:
            rows = conn.execute("SELECT id, title, body FROM articles WHERE typeof(body)='text'").fetchall()
            # Rebuild FTS clean
            conn.execute("DELETE FROM articles_fts")
            for _row in rows:
                _blob = _compress(_row["body"])
                conn.execute("UPDATE articles SET body=? WHERE id=?", (_blob, _row["id"]))
                conn.execute(
                    "INSERT INTO articles_fts(rowid, title, body) VALUES (?,?,?)",
                    (_row["id"], _row["title"] or "", _body_for_fts(_row["body"] or "")),
                )
        # Migrate: add facts column if not present (for databases created before this feature)
        _cols = {row[1] for row in conn.execute("PRAGMA table_info(articles)")}
        if "facts" not in _cols:
            conn.execute("ALTER TABLE articles ADD COLUMN facts TEXT")
        # Migrate: drop sections column (data is now derived from body at read time)
        if "sections" in _cols:
            conn.execute("ALTER TABLE articles DROP COLUMN sections")
        # Migrate: drop legacy metadata columns if present
        # SQLite refuses DROP COLUMN when an index references that column, so
        # we first detect and drop any such indexes.
        for _col in ("source", "source_id", "source_hash", "added_at", "updated_at"):
            if _col in _cols:
                for _idx in conn.execute("PRAGMA index_list(articles)").fetchall():
                    _idx_name = _idx[1]
                    _idx_cols = {r[2] for r in conn.execute(f"PRAGMA index_info({_idx_name})")}
                    if _col in _idx_cols:
                        conn.execute(f"DROP INDEX IF EXISTS [{_idx_name}]")
                conn.execute(f"ALTER TABLE articles DROP COLUMN {_col}")
        # Migrate: drop categories column and tables
        if "categories" in _cols:
            conn.execute("ALTER TABLE articles DROP COLUMN categories")
        _tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "article_categories" in _tables:
            conn.execute("DROP TABLE article_categories")
        if "categories" in _tables:
            conn.execute("DROP TABLE categories")


def init_db() -> None:
    with db_connection() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        apply_sqlite_migrations(
            conn,
            (SQLiteMigration(1, "adopt current reference schema", _migrate_legacy_schema),),
            database_label=str(get_db_path()),
        )
# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _word_count(text: Optional[str]) -> Optional[int]:
    if not text:
        return None
    return len(text.split())


def _parse_json_list(value: Optional[str]) -> list:
    if not value:
        return []
    try:
        return json.loads(value)
    except Exception:
        return []


_ARTICLE_META_COLS = (
    "id", "title", "redirect_to", "summary", "word_count",
)
_ARTICLE_FULL_COLS = _ARTICLE_META_COLS + ("body", "facts")


def body_to_sections(body: Optional[str]) -> list[dict]:
    """Derive [{title, content}] sections from the inline == Heading == markers in body."""
    if not body:
        return []
    sections: list[dict] = []
    current_title: Optional[str] = None
    current_parts: list[str] = []
    for line in body.split("\n\n"):
        m = _HEADING_RE.match(line.strip())
        if m:
            if current_title is not None:
                sections.append({"title": current_title,
                                  "content": "\n\n".join(current_parts).strip()})
            current_title = m.group(1)
            current_parts = []
        else:
            if line.strip():
                current_parts.append(line)
    if current_title is not None:
        sections.append({"title": current_title,
                          "content": "\n\n".join(current_parts).strip()})
    return sections


def _row_to_dict(row: sqlite3.Row, full: bool = False) -> dict:
    cols = _ARTICLE_FULL_COLS if full else _ARTICLE_META_COLS
    d = {c: row[c] for c in cols}
    if full:
        d["body"]     = _decompress(d.get("body"))
        d["sections"] = body_to_sections(d.get("body"))
        d["facts"]    = _parse_json_list(d.get("facts"))
    return d


# ---------------------------------------------------------------------------
# Article CRUD
# ---------------------------------------------------------------------------

def get_article_by_title(title: str, full: bool = True) -> Optional[dict]:
    cols = ", ".join(_ARTICLE_FULL_COLS if full else _ARTICLE_META_COLS)
    with db_connection() as conn:
        row = conn.execute(
            f"SELECT {cols} FROM articles WHERE title = ?", (title,)
        ).fetchone()
    return _row_to_dict(row, full=full) if row else None


def get_article_by_id(article_id: int, full: bool = True) -> Optional[dict]:
    cols = ", ".join(_ARTICLE_FULL_COLS if full else _ARTICLE_META_COLS)
    with db_connection() as conn:
        row = conn.execute(
            f"SELECT {cols} FROM articles WHERE id = ?", (article_id,)
        ).fetchone()
    return _row_to_dict(row, full=full) if row else None


def resolve_article(title: str) -> Optional[dict]:
    """Fetch article, following up to 5 levels of redirect."""
    seen: set[str] = set()
    redirected_from: Optional[str] = None
    current = title
    while current and current not in seen:
        seen.add(current)
        article = get_article_by_title(current, full=True)
        if article is None:
            return None
        if not article["redirect_to"]:
            if redirected_from:
                article["redirected_from"] = redirected_from
            return article
        redirected_from = redirected_from or current
        current = article["redirect_to"]
    return None


def list_articles(limit: int = 100, offset: int = 0) -> list[dict]:
    cols = ", ".join(_ARTICLE_META_COLS)
    with db_connection() as conn:
        rows = conn.execute(
            f"SELECT {cols} FROM articles WHERE redirect_to IS NULL "
            f"ORDER BY title LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


def upsert_article(
    title: str,
    body: Optional[str],
    summary: Optional[str] = None,
    facts: Optional[list] = None,
    redirect_to: Optional[str] = None,
    link_titles: Optional[list[str]] = None,
    conn: Optional[sqlite3.Connection] = None,
    **_ignored,
) -> dict:
    """Insert or update an article."""
    title      = title.strip()
    wc         = _word_count(body)
    facts_json = json.dumps(facts or [])

    def _upsert(active_conn: sqlite3.Connection) -> int:
        existing = active_conn.execute(
            "SELECT id FROM articles WHERE title = ?", (title,)
        ).fetchone()

        fts_body        = _body_for_fts(body)
        compressed_body = _compress(body)
        if existing:
            article_id = existing["id"]
            # Update FTS with tag-stripped text before storing compressed
            active_conn.execute(
                "INSERT INTO articles_fts(articles_fts, rowid, title, body) VALUES('delete',?,?,?)",
                (article_id, title, fts_body),
            )
            active_conn.execute(
                "INSERT INTO articles_fts(rowid, title, body) VALUES(?,?,?)",
                (article_id, title, fts_body),
            )
            active_conn.execute("""
                UPDATE articles
                SET redirect_to=?, summary=?, body=?,
                    facts=?, word_count=?
                WHERE id=?
            """, (redirect_to, summary, compressed_body,
                  facts_json, wc, article_id))
            active_conn.execute("DELETE FROM links WHERE from_id=?", (article_id,))
        else:
            cur = active_conn.execute("""
                INSERT INTO articles
                    (title, redirect_to, summary, body,
                     facts, word_count)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (title, redirect_to, summary, compressed_body,
                  facts_json, wc))
            article_id = cur.lastrowid
            # Sync FTS with tag-stripped text after insert
            active_conn.execute(
                "INSERT INTO articles_fts(rowid, title, body) VALUES(?,?,?)",
                (article_id, title, fts_body),
            )

        # Insert links (to_id resolved later)
        for lt in (link_titles or []):
            active_conn.execute(
                "INSERT INTO links (from_id, to_title) VALUES (?, ?)",
                (article_id, lt),
            )
        return int(article_id)

    if conn is None:
        with db_connection() as owned_conn:
            article_id = _upsert(owned_conn)
        return get_article_by_id(article_id, full=False)

    article_id = _upsert(conn)
    return {"id": article_id, "title": title}


def delete_article(title: str) -> bool:
    with db_connection() as conn:
        row = conn.execute("SELECT id FROM articles WHERE title=?", (title,)).fetchone()
        if not row:
            return False
        conn.execute(
            "INSERT INTO articles_fts(articles_fts, rowid, title, body) VALUES('delete',?,?,'')",
            (row["id"], title),
        )
        conn.execute("DELETE FROM articles WHERE id=?", (row["id"],))
    return True


def delete_all_articles() -> int:
    """Delete all articles, links, and FTS data, then vacuum. Returns number of article rows deleted."""
    with db_connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        conn.execute("DELETE FROM links")
        conn.execute("DELETE FROM articles")
        conn.execute("DELETE FROM articles_fts")
    # VACUUM must run outside any transaction (autocommit mode).
    conn = sqlite3.connect(str(get_db_path()), isolation_level=None)
    try:
        conn.execute("VACUUM")
    finally:
        conn.close()
    return count


def get_random_article() -> Optional[dict]:
    cols = ", ".join(_ARTICLE_META_COLS)
    with db_connection() as conn:
        row = conn.execute(
            f"SELECT {cols} FROM articles WHERE redirect_to IS NULL "
            f"ORDER BY RANDOM() LIMIT 1"
        ).fetchone()
    return _row_to_dict(row) if row else None


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------

def resolve_links(
    batch_size: int = 500,
    *,
    should_stop: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> int:
    """Resolve a bounded snapshot of links in one forward, cancellable pass."""
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    total_resolved = 0
    checked = 0
    last_rowid = 0
    upper_rowid = None
    while not (should_stop and should_stop()):
        try:
            with db_connection() as conn:
                if should_stop:
                    conn.set_progress_handler(lambda: int(should_stop()), 1000)
                try:
                    if upper_rowid is None:
                        upper_rowid = conn.execute("SELECT MAX(rowid) FROM links").fetchone()[0] or 0
                    rows = conn.execute("""
                        SELECT pending.rowid, (
                            SELECT id FROM articles
                            WHERE lower(title) = lower(pending.to_title)
                            ORDER BY id LIMIT 1
                        ) AS target_id
                        FROM links AS pending
                        WHERE pending.to_id IS NULL
                          AND pending.rowid > ? AND pending.rowid <= ?
                        ORDER BY pending.rowid
                        LIMIT ?
                    """, (last_rowid, upper_rowid, batch_size)).fetchall()
                    if not rows:
                        break
                    if should_stop and should_stop():
                        return total_resolved
                    cur = conn.executemany(
                        "UPDATE links SET to_id = ? WHERE rowid = ? AND to_id IS NULL",
                        [(row[1], row[0]) for row in rows if row[1] is not None],
                    )
                    resolved = cur.rowcount
                finally:
                    conn.set_progress_handler(None, 0)
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT and should_stop and should_stop():
                return total_resolved
            raise
        last_rowid = rows[-1][0]
        checked += len(rows)
        total_resolved += resolved
        if on_progress:
            on_progress(checked, total_resolved)
    return total_resolved


def get_unresolved_link_titles(limit: int = 10_000) -> list[str]:
    """Return distinct to_title values in links that have no matching articles row.

    These are the titles that were linked to but never imported â€” likely redirects
    or articles just outside the crawl boundary.
    """
    with db_connection() as conn:
        rows = conn.execute("""
            SELECT DISTINCT l.to_title
            FROM links l
            WHERE l.to_id IS NULL
              AND l.to_title IS NOT NULL
            ORDER BY l.to_title
            LIMIT ?
        """, (limit,)).fetchall()
    return [r["to_title"] for r in rows]


def get_links(title: str) -> list[dict]:
    """Outbound links from an article."""
    with db_connection() as conn:
        rows = conn.execute("""
            SELECT l.to_title,
                   COALESCE(l.to_id, late.id)          AS to_id,
                   COALESCE(a.summary, late.summary)    AS summary
            FROM links l
            JOIN articles src ON src.title=? AND src.id=l.from_id
            LEFT JOIN articles a    ON a.id=l.to_id
            LEFT JOIN articles late ON late.title=l.to_title AND l.to_id IS NULL
            ORDER BY l.to_title
        """, (title,)).fetchall()
    return [{"to_title": r["to_title"], "to_id": r["to_id"], "summary": r["summary"]} for r in rows]


def get_backlinks(title: str, limit: int = 50, offset: int = 0) -> list[dict]:
    """Articles that link to the given article title."""
    with db_connection() as conn:
        rows = conn.execute("""
            SELECT src.id, src.title, src.summary
            FROM links l
            JOIN articles target ON target.title=? AND target.id=l.to_id
            JOIN articles src    ON src.id=l.from_id
            ORDER BY src.title
            LIMIT ? OFFSET ?
        """, (title, limit, offset)).fetchall()
    return [{"id": r["id"], "title": r["title"], "summary": r["summary"]} for r in rows]


def search_articles(
    q: Optional[str] = None,
    title: Optional[str] = None,
    limit: int = 20,
    offset: int = 0,
) -> list[dict]:
    meta_cols = ", ".join(f"a.{c}" for c in _ARTICLE_META_COLS)

    if q:
        q_text = q.strip()
        simple_q = bool(_SIMPLE_Q_RE.fullmatch(q_text))
        prefix_results: list[dict] = []
        seen_ids: set[int] = set()

        if simple_q:
            prefix_results = search_articles(title=q_text, limit=limit, offset=offset)
            seen_ids       = {int(r["id"]) for r in prefix_results if r.get("id") is not None}
            if len(prefix_results) >= limit:
                return prefix_results

        # FTS path
        with db_connection() as conn:
            fts_q = fts_build_query(q)
            if not fts_q:
                return prefix_results
            rows = conn.execute(f"""
                SELECT {meta_cols},
                       bm25(articles_fts) AS score
                FROM articles_fts
                JOIN articles a ON a.id=articles_fts.rowid
                WHERE articles_fts MATCH :q
                  AND a.redirect_to IS NULL
                ORDER BY score
                LIMIT :lim OFFSET :off
            """, {"q": fts_q, "lim": limit, "off": offset}).fetchall()
        results = list(prefix_results)
        for r in rows:
            if r["id"] in seen_ids:
                continue
            d = _row_to_dict(r)
            d["score"] = r["score"]
            results.append(d)
            if len(results) >= limit:
                break
        return results

    # Non-FTS: title prefix filter
    clauses = ["a.redirect_to IS NULL"]
    params: list = []
    if title:
        clauses.append("a.title LIKE ? ESCAPE '\\'")
        params.append(title.replace("%", "\\%").replace("_", "\\_") + "%")
    where = " AND ".join(clauses)
    params += [limit, offset]
    with db_connection() as conn:
        rows = conn.execute(
            f"SELECT {meta_cols} FROM articles a WHERE {where} "
            f"ORDER BY a.title LIMIT ? OFFSET ?",
            params,
        ).fetchall()
    return [_row_to_dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def get_status() -> dict:
    with db_connection() as conn:
        row = conn.execute("""
            SELECT
                SUM(redirect_to IS NULL)     AS total_articles,
                SUM(redirect_to IS NOT NULL) AS total_redirects,
                (SELECT COUNT(*) FROM links)                     AS total_links,
                (SELECT COUNT(*) FROM links WHERE to_id IS NULL)  AS unresolved_links
            FROM articles
        """).fetchone()
    return {
        "total_articles":   row["total_articles"]   or 0,
        "db_size_bytes":    get_db_path().stat().st_size,
        "total_redirects":  row["total_redirects"]  or 0,
        "total_links":      row["total_links"]       or 0,
        "unresolved_links": row["unresolved_links"]  or 0,
    }
