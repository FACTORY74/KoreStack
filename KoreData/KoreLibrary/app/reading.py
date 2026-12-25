"""Explicitly saved bookmarks and text annotations."""

from time import time_ns

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import database as db

router = APIRouter(prefix="/api/reading")
FIELDS = "id,label,block,fraction,quote,text_offset,note,annotation"


class Bookmark(BaseModel):
    block: int = Field(ge=0, le=2**31 - 1)
    fraction: float = Field(ge=0, le=1)
    quote: str | None = Field(None, max_length=4000)
    text_offset: int | None = Field(None, ge=0, le=2**31 - 1)
    label: str = Field(min_length=1, max_length=120, pattern=r"\S")


class Annotation(Bookmark):
    quote: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    note: str = Field("", max_length=4000)


def save(conn, ref, item: Bookmark):
    values = {"book": ref, "note": None, "annotation": int(isinstance(item, Annotation)),
              "updated": time_ns(), **item.model_dump()}
    conn.execute("""
        INSERT INTO locations(book,label,block,fraction,quote,text_offset,note,annotation,updated)
        VALUES (:book,:label,:block,:fraction,:quote,:text_offset,:note,:annotation,:updated)
    """, values)
    return dict(conn.execute(f"SELECT {FIELDS} FROM locations WHERE id=last_insert_rowid()").fetchone())


@router.post("/{book_ref}/annotations", status_code=201)
def annotate(book_ref: str, item: Annotation):
    try:
        with db.reading_db(book_ref) as (conn, ref):
            return save(conn, ref, item)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/{book_ref}/annotations/{mark_id}", status_code=204)
def remove_annotation(book_ref: str, mark_id: int):
    try:
        with db.reading_db(book_ref) as (conn, ref):
            if not conn.execute("DELETE FROM locations WHERE book=? AND id=? AND annotation=1",
                                (ref, mark_id)).rowcount:
                raise HTTPException(404, "Annotation not found.")
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


def overview(catalog=None):
    """Resolve titles without loading bodies or returning removed books."""
    if not (db.DATA_DIR / "reading.sqlite3").exists():
        return []
    items, books = [], {}
    with db.reading_db() as (conn, _):
        rows = conn.execute(f"SELECT book,{FIELDS} FROM locations ORDER BY updated DESC,id DESC")
        for row in rows:
            ref = row["book"]
            if catalog and ref.partition(":")[0] != catalog.lower():
                continue
            item = dict(row)
            if ref not in books:
                try:
                    books[ref] = db.get_book(ref, include_body=False)
                except ValueError:
                    books[ref] = None
            if books[ref]:
                items.append({**item, "title": books[ref]["title"]})
    return items
