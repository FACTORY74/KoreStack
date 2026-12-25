# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# gateway library module. This file groups related implementation behind a focused module boundary;
# callers use its types and functions instead of duplicating its local policy or mechanics.
# MARK: FUNCTIONS
# Function inventory:
# - _service_not_ready_error: Implements the  service not ready error operation for this module.
# - find_library_book: Finds library book for this module.
# - _rank: Implements the  rank operation for this module.
# - get_library_index: Returns library index for this module.
# - get_library_book_chunk: Returns library book chunk for this module.
# - update_library_book: Updates library book for this module.
# - repair_library_book_anchors: Implements the repair library book anchors operation for this module.
# - search_library: Implements the search library operation for this module.
# ====================================================================================================

from __future__ import annotations

import math
from urllib.parse import quote
from typing import Any


def _service_not_ready_error() -> dict:
    return {"error": "KoreDataGateway is still starting up — retry in a moment"}


async def find_library_book(
    client,
    *,
    title: str,
    chunk_size: int,
) -> dict:
    if client is None:
        return _service_not_ready_error()
    response = await client.get("/search", params={"title": title, "limit": 20}, timeout=10.0)
    if response.status_code != 200:
        return {"error": f"HTTP {response.status_code}"}
    books = response.json()
    if not isinstance(books, list):
        books = books.get("value", [])

    query_lower = title.lower()

    def _rank(book: dict) -> int:
        book_title = (book.get("title") or "").lower()
        if book_title == query_lower:
            return 0
        if book_title.startswith(query_lower):
            return 1
        return 2

    books.sort(key=_rank)
    return {
        "count": len(books),
        "matches": [
            {
                "book_id":    book.get("route_id") or f"{book.get('catalog')}:{book.get('id')}",
                "title":      book.get("title"),
                "author":     book.get("author"),
                "year":       book.get("year"),
                "genre":      book.get("genre"),
                "word_count": book.get("word_count"),
                "chunks":     math.ceil((book.get("word_count") or 0) * 5 / chunk_size) or None,
            }
            for book in books
        ],
    }


async def get_library_index(
    client,
    *,
    chunk_size: int,
) -> dict:
    if client is None:
        return _service_not_ready_error()
    response = await client.get("/books", params={"limit": 200, "offset": 0}, timeout=15.0)
    if response.status_code != 200:
        return {"error": f"HTTP {response.status_code}"}
    data  = response.json()
    books = data if isinstance(data, list) else data.get("value", [])
    return {
        "count": len(books),
        "books": [
            {
                "book_id":    book.get("route_id") or f"local:{book.get('id')}",
                "title":      book.get("title"),
                "author":     book.get("author"),
                "year":       book.get("year"),
                "catalog":    book.get("catalog"),
                "genre":      book.get("genre"),
                "word_count": book.get("word_count"),
                "chunks":     math.ceil((book.get("word_count") or 0) * 5 / chunk_size) or None,
            }
            for book in books
        ],
    }


async def get_library_book_chunk(
    client,
    *,
    book_id: str,
    offset_chars: int,
    length_chars: int,
) -> dict:
    if client is None:
        return _service_not_ready_error()
    length_chars = max(100, min(length_chars, 16000))
    offset_chars = max(0, offset_chars)
    response = await client.get(
        f"/books/{book_id}/chunk",
        params={"offset": offset_chars, "length": length_chars},
        timeout=15.0,
    )
    if response.status_code == 404:
        return {"error": f"Library book not found: id={book_id}"}
    if response.status_code != 200:
        return {"error": f"HTTP {response.status_code}"}
    data = response.json()
    if offset_chars > 0:
        return {
            "chunk":        data.get("chunk"),
            "offset_chars": data.get("offset_chars"),
            "next_offset":  data.get("next_offset"),
            "total_chars":  data.get("total_chars"),
            "has_more":     data.get("has_more"),
        }
    return data


async def update_library_book(
    client,
    *,
    book_id: str,
    title: str | None = None,
    body: str | None = None,
    author: str | None = None,
    year: int | None = None,
    language: str | None = None,
    genre: str | None = None,
    notes: str | None = None,
    source: str | None = None,
    source_id: str | None = None,
) -> dict:
    if client is None:
        return _service_not_ready_error()
    payload: dict[str, Any] = {}
    for key, value in (
        ("title", title),
        ("body", body),
        ("author", author),
        ("year", year),
        ("language", language),
        ("genre", genre),
        ("notes", notes),
        ("source", source),
        ("source_id", source_id),
    ):
        if value is not None:
            payload[key] = value
    response = await client.patch(
        f"/books/{quote(book_id, safe='')}",
        json=payload,
        timeout=15.0,
    )
    if response.status_code == 404:
        return {"error": f"Library book not found: id={book_id}"}
    if response.status_code != 200:
        return {"error": f"HTTP {response.status_code}"}
    return response.json()


async def repair_library_book_anchors(
    client,
    *,
    book_id: str,
) -> dict:
    if client is None:
        return _service_not_ready_error()
    response = await client.post(
        f"/books/{quote(book_id, safe='')}/repair-anchors",
        timeout=15.0,
    )
    if response.status_code == 404:
        return {"error": f"Library book not found: id={book_id}"}
    if response.status_code != 200:
        return {"error": f"HTTP {response.status_code}"}
    return response.json()


async def search_library(
    client,
    *,
    query: str,
    limit: int,
    cfg: dict[str, Any],
    build_artifact_ref,
) -> dict:
    params = {"q": query, "limit": limit}
    response = await client.get("/api/search", params=params, timeout=10.0)
    if response.status_code != 200:
        return {"status": "error", "results": [], "error": f"HTTP {response.status_code}", "warnings": []}
    payload = response.json() or []
    if not isinstance(payload, list):
        return {"status": "error", "results": [], "error": "Library search returned a non-list payload.", "warnings": []}
    return {
        "status": "ok",
        "results": [
            {
                "domain":       "library",
                "type":         "library_book",
                "artifact_ref": build_artifact_ref("library_book", book_id=book.get("route_id") or book.get("id")),
                "id":           book.get("route_id") or book.get("id"),
                "local_id":     book.get("id"),
                "catalog":      book.get("catalog"),
                "route_id":     book.get("route_id") or book.get("id"),
                "title":        book.get("title", ""),
                "author":       book.get("author", ""),
                "snippet":      book.get("snippet") or (book.get("notes") or "")[:300],
                "url":          cfg["korelibrary_url"].rstrip("/") + (
                    book.get("passage_url") or f"/ui/library/{book.get('route_id') or book.get('id')}"),
                **{key: cfg["korelibrary_url"].rstrip("/") + book[key]
                   for key in ("book_url", "chapter_url", "passage_url") if book.get(key)},
                **{key: book[key] for key in ("chapter", "citation", "quote", "offset_chars", "length_chars", "year")
                   if key in book},
                "score":        book.get("score"),
            }
            for book in payload[:limit]
        ],
        "error":    "",
        "warnings": [],
    }
