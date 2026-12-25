"""Collection facets, reusable search URLs and within-book evidence."""
import json
from collections import Counter
from itertools import islice
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app import database as db, passages

router = APIRouter()


def selection(values):
    return [c.strip() for item in values for c in item.split(",") if c.strip()] or None


def browse(catalogs):
    counts = {name: Counter() for name in ("author", "genre", "century", "subject")}
    for catalog in db._selected_catalog_ids(catalogs=catalogs):
        with db.db_connection(catalog) as conn:
            for row in conn.execute(f"SELECT author,genre,year,{db.metadata_column(conn)} FROM books"):
                for name in ("author", "genre"):
                    if row[name]:
                        counts[name][row[name]] += 1
                year = row["year"]
                if year:
                    counts["century"][(1 if year > 0 else -1) * ((abs(year) + 99) // 100)] += 1
                counts["subject"].update(set(json.loads(row["metadata"]).get("subjects", [])))
    return {name: dict(sorted(counter.items())) for name, counter in counts.items()}


@router.get("/api/browse")
def facets(catalogs: list[str] = Query(default=[])):
    try:
        return browse(selection(catalogs))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def book_passages(book_id, q, limit, base=""):
    catalog, local_id = db.parse_book_ref(book_id)
    with db.db_connection(catalog) as conn:
        row = conn.execute("SELECT title,author,year,body FROM books WHERE id=?", (local_id,)).fetchone()
    if not row:
        raise ValueError("Book not found")
    book = dict(row, route_id=db.make_book_ref(catalog, local_id))
    body = book.pop("body")
    hits = passages.matches(db._body_blocks(body), q) if body else ()
    return [{**book, **passages.cite(book, hit, base)} for hit in islice(hits, max(1, min(limit, 50)))]


@router.get("/api/passages")
def find_passages(book_id: str, q: str, limit: int = 10):
    try:
        return book_passages(book_id, q, limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class SavedSearch(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    query: str = Field(max_length=8192)


def _ensure_table(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS saved_searches (
        id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, query TEXT NOT NULL)""")


@router.get("/api/saved-searches")
def saved_searches():
    with db.reading_db() as (conn, _):
        _ensure_table(conn)
        return [dict(row) for row in conn.execute("SELECT * FROM saved_searches ORDER BY name")]


@router.post("/api/saved-searches")
def save_search(data: SavedSearch):
    fields = {"q", "title", "author", "year", "language", "genre", "subject", "century", "catalog", "catalogs", "limit"}
    params = [(k, v) for k, v in parse_qsl(data.query) if k in fields and v.strip()]
    if not data.name.strip() or not any(k != "limit" for k, v in params):
        raise HTTPException(400, "Enter a name and at least one search parameter.")
    with db.reading_db() as (conn, _):
        _ensure_table(conn)
        conn.execute("""INSERT INTO saved_searches(name, query) VALUES(?,?)
                        ON CONFLICT(name) DO UPDATE SET query=excluded.query""",
                     (data.name.strip(), urlencode(params)))
    return {"name": data.name.strip()}


@router.delete("/api/saved-searches/{search_id}", status_code=204)
def forget_search(search_id: int):
    with db.reading_db() as (conn, _):
        _ensure_table(conn)
        if not conn.execute("DELETE FROM saved_searches WHERE id=?", (search_id,)).rowcount:
            raise HTTPException(404, "Saved search not found")
