# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# endpoint ui module. This file groups related implementation behind a focused module boundary;
# callers use its types and functions instead of duplicating its local policy or mechanics.
# MARK: FUNCTIONS
# Function inventory:
# - _parse_year: Implements the  parse year operation for this module.
# - repair_kore_anchors: Implements the repair kore anchors operation for this module.
# - register_library_ui: Registers library ui for this module.
# - route_root: Implements the route root operation for this module.
# - route_ui: Implements the route ui operation for this module.
# - route_ui_library_index: Implements the route ui library index operation for this module.
# - route_ui_library_search: Implements the route ui library search operation for this module.
# - route_ui_library_import: Implements the route ui library import operation for this module.
# - route_ui_library_import_manual: Implements the route ui library import manual operation for this module.
# - route_ui_library_book_edit: Implements the route ui library book edit operation for this module.
# - route_ui_library_book_edit_post: Implements the route ui library book edit post operation for this module.
# - route_ui_library_book_delete: Implements the route ui library book delete operation for this module.
# - route_ui_library_book_move: Implements the route ui library book move operation for this module.
# - route_ui_library_repair_anchors: Implements the route ui library repair anchors operation for this module.
# - route_ui_library_book: Implements the route ui library book operation for this module.
# ====================================================================================================

import os
import re as _re
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, FileSystemLoader
from KoreCommon.service_app import register_suite_config_js
from KoreCommon.service_app import register_ui_elements_assets

from app import catalogs as collections
from app.builder import register_builder, source_defaults
from app.maintenance import register_maintenance
from app import discovery
from app import reading
from app.books import chapter_sections, render_book
from app.metadata import FIELDS
from app.database import (
    add_book,
    delete_book,
    get_book,
    get_status,
    list_books,
    list_catalogs,
    move_book,
    search_books,
    update_book,
    update_book_body,
)

_LIBRARY_UI_ROOT = Path(
    os.environ.get(
        "KORE_KORELIBRARY_UI_DIR",
        str(Path(__file__).resolve().parents[3] / "KoreUI" / "KoreData" / "KoreLibrary"),
    )
).resolve()
TEMPLATES_DIR = Path(
    os.environ.get(
        "KORE_KORELIBRARY_TEMPLATES_DIR",
        str(_LIBRARY_UI_ROOT / "templates"),
    )
).resolve()
_SHARED_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "KoreUI" / "KoreData" / "KoreDataGateway" / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.globals["metadata_fields"] = FIELDS
templates.env.loader = ChoiceLoader([
    FileSystemLoader(str(TEMPLATES_DIR)),
    FileSystemLoader(str(_SHARED_TEMPLATES_DIR)),
])

_UI_ELEMENTS_ASSETS = Path(
    os.environ.get(
        "KORE_UIELEMENTS_ASSETS_DIR",
        str(Path(__file__).resolve().parents[3] / "KoreUI" / "UIElements" / "assets"),
    )
).resolve()


def _parse_year(value: Optional[str]) -> Optional[int]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid year: {value!r}")


def repair_kore_anchors(body: str) -> str:
    toc_ids: list[str] = []
    seen: set[str]     = set()
    for anchor_id in _re.findall(r'\[[^\]]*\]\(#([^)]+)\)', body):
        if anchor_id not in seen:
            seen.add(anchor_id)
            toc_ids.append(anchor_id)

    placeholders = _re.findall(r'KORE\\_ANCHOR\\_\d+\\_END', body)
    if not placeholders:
        return body
    if len(placeholders) != len(toc_ids):
        return body

    result = body
    for placeholder, anchor_id in zip(placeholders, toc_ids):
        result = result.replace(placeholder, f'<span id="{anchor_id}"></span>', 1)
    return result


async def _submitted_fields(request: Request) -> dict:
    return dict(await request.form())


def _form_metadata(submitted):
    return {key: submitted[key].splitlines() if key == "subjects" else submitted[key]
            for key in FIELDS if key in submitted}


def register_library_ui(app: FastAPI) -> None:
    register_suite_config_js(app)
    register_ui_elements_assets(app, _UI_ELEMENTS_ASSETS)
    register_builder(app, templates)
    register_maintenance(app, templates)

    @app.get("/", include_in_schema=False)
    def route_root():
        return RedirectResponse("/ui/library")

    @app.get("/ui", include_in_schema=False)
    def route_ui():
        return RedirectResponse("/ui/library")

    @app.get("/ui/library", response_class=HTMLResponse, include_in_schema=False)
    def route_ui_library_index(request: Request, limit: int = 200, offset: int = 0, catalog: Optional[str] = None):
        try:
            books    = list_books(limit=limit, offset=offset, catalog=catalog)
            status   = get_status(catalog=catalog)
            catalogs = list_catalogs()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return templates.TemplateResponse(
            request,
            "library_index.html",
            {
                "books":    books,
                "total":    status.get("total_books", len(books)),
                "limit":    limit,
                "offset":   offset,
                "catalog":  catalog or "",
                "catalogs": catalogs,
            },
        )

    @app.get("/ui/library/collections", response_class=HTMLResponse, include_in_schema=False)
    def route_collections(request: Request, catalog: str = "", health: bool = False):
        report = collections.health_report(catalog or "local") if health else None
        catalogs = collections.overview()
        current = next((c for c in catalogs if c["id"] == (catalog or "local")), None)
        if current is None:
            raise HTTPException(404, "Collection not found.")
        return templates.TemplateResponse(request, "library_collections.html", {
            "catalogs": catalogs, "current": current, "books": collections.inventory(current["id"]),
            "report": report,
            "assessed": {b["id"]: b for b in report["books"]} if report else {},
            "targets": [c for c in catalogs if not c["read_only"] and c["id"] != current["id"]],
        })

    @app.get("/ui/library/search", response_class=HTMLResponse, include_in_schema=False)
    def route_ui_library_search(
        request: Request,
        q: Optional[str]        = None,
        subject: str            = "",
        century: str            = "",
        author: Optional[str]   = None,
        title: Optional[str]    = None,
        year: Optional[str]     = None,
        language: Optional[str] = None,
        genre: Optional[str]    = None,
        catalog: Optional[str]  = None,
        limit: int              = 50,
        offset: int             = 0,
    ):
        year_int = _parse_year(year)
        selected = discovery.selection(request.query_params.getlist("catalogs") or [catalog or ""])
        searched = any([q, author, title, year_int is not None, language, genre, subject, century, selected])
        limit = max(1, min(500, limit))
        offset = max(0, offset)
        results     = []
        search_error = ""
        facets = {}
        try:
            facets = discovery.browse(selected)
            if searched:
                results = search_books(
                    subject   = subject,
                    century   = _parse_year(century),
                    q         = q,
                    author    = author,
                    title     = title,
                    year      = year_int,
                    language  = language,
                    genre     = genre,
                    limit     = limit,
                    offset    = offset,
                    catalog   = catalog,
                    catalogs  = selected,
                    fts_scope = "all",
                )
        except ValueError as exc:
            search_error = str(exc)
        catalogs = list_catalogs()
        return templates.TemplateResponse(
            request,
            "library_search.html",
            {
                "results":  results,
                "searched": searched,
                "selected": selected or [],
                "facets": facets,
                "saved": discovery.saved_searches(),
                "subject": subject,
                "century": century,
                "offset": offset,
                "prev_query": request.url.include_query_params(offset=max(0, offset-limit)).query,
                "next_query": request.url.include_query_params(offset=offset+limit).query,
                "q":        q or "",
                "author":   author or "",
                "title":    title or "",
                "year":     year_int or "",
                "language": language or "",
                "genre":    genre or "",
                "catalog":  catalog or "",
                "limit":    limit,
                "catalogs": catalogs,
                "search_error": search_error,
            },
        )

    @app.get("/ui/library/import", response_class=HTMLResponse, include_in_schema=False)
    def route_ui_library_import(request: Request, error: Optional[str] = None, catalog: str = ""):
        return templates.TemplateResponse(
            request,
            "library_import.html",
            {"error": error, "catalogs": list_catalogs(), "catalog": catalog, "kiwix_url": source_defaults()[0]},
        )

    @app.post("/ui/library/import/manual", response_class=HTMLResponse, include_in_schema=False)
    def route_ui_library_import_manual(
        request: Request,
        title:    str           = Form(...),
        body:     Optional[str] = Form(None),
        author:   Optional[str] = Form(None),
        year:     Optional[str] = Form(None),
        language: Optional[str] = Form(None),
        genre:    Optional[str] = Form(None),
        notes:    Optional[str] = Form(None),
        catalog:  Optional[str] = Form(None),
        submitted: dict = Depends(_submitted_fields),
    ):
        year_int = _parse_year(year)
        try:
            book = add_book(
                metadata = _form_metadata(submitted),
                title    = title,
                body     = body,
                author   = author,
                year     = year_int,
                language = language,
                genre    = genre,
                notes    = notes,
                catalog  = catalog,
            )
        except ValueError as exc:
            return templates.TemplateResponse(
                request,
                "library_import.html",
                {"error": str(exc), "catalogs": list_catalogs(), "catalog": catalog},
                status_code=400,
            )
        book_id = book.get("route_id") or book.get("id")
        return RedirectResponse(url=f"/ui/library/{book_id}", status_code=303)

    @app.get("/ui/library/{book_id:path}/edit", response_class=HTMLResponse, include_in_schema=False)
    def route_ui_library_book_edit(request: Request, book_id: str):
        book = get_book(book_id, include_body=True)
        if book is None:
            raise HTTPException(status_code=404, detail="Book not found")
        return templates.TemplateResponse(
            request,
            "library_edit.html",
            {"book": book, "error": None, "catalogs": list_catalogs()},
        )

    @app.post("/ui/library/{book_id:path}/edit", response_class=HTMLResponse, include_in_schema=False)
    def route_ui_library_book_edit_post(
        request:   Request,
        book_id:   str,
        title:     str           = Form(...),
        body:      Optional[str] = Form(None),
        author:    Optional[str] = Form(None),
        year:      Optional[str] = Form(None),
        language:  Optional[str] = Form(None),
        genre:     Optional[str] = Form(None),
        notes:     Optional[str] = Form(None),
        source:    Optional[str] = Form(None),
        submitted: dict = Depends(_submitted_fields),
    ):
        if get_book(book_id, include_body=False) is None:
            raise HTTPException(status_code=404, detail="Book not found")
        payload: dict = {"title": title, "metadata": _form_metadata(submitted)}
        if "source_id" in submitted:
            payload["source_id"] = submitted["source_id"].strip() or None
        if body is not None:
            payload["body"] = body
        for key, value in {"author": author, "language": language, "genre": genre,
                           "notes": notes, "source": source}.items():
            if key in submitted:
                payload[key] = (value or "").strip() or None
        if "year" in submitted:
            payload["year"] = _parse_year(year)
        try:
            update_book(book_id, payload)
        except ValueError as exc:
            book = get_book(book_id, include_body=True)
            return templates.TemplateResponse(
                request,
                "library_edit.html",
                {"book": book, "error": str(exc), "catalogs": list_catalogs()},
                status_code=400,
            )
        return RedirectResponse(url=f"/ui/library/{book_id}", status_code=303)

    @app.post("/ui/library/{book_id:path}/delete", include_in_schema=False)
    def route_ui_library_book_delete(book_id: str):
        try:
            deleted = delete_book(book_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="Book not found")
        return RedirectResponse(url="/ui/library", status_code=303)

    @app.post("/ui/library/{book_id:path}/move", include_in_schema=False)
    def route_ui_library_book_move(book_id: str, catalog: str = Form(...)):
        try:
            new_book = move_book(book_id, dest_catalog=catalog)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if new_book is None:
            raise HTTPException(status_code=404, detail="Book not found")
        new_id = new_book.get("route_id") or new_book.get("id")
        return RedirectResponse(url=f"/ui/library/{new_id}", status_code=303)

    @app.post("/ui/library/{book_id:path}/repair-anchors", include_in_schema=False)
    def route_ui_library_repair_anchors(book_id: str):
        book = get_book(book_id, include_body=True)
        if book is None:
            raise HTTPException(status_code=404, detail="Book not found")
        body     = book.get("body") or ""
        repaired = repair_kore_anchors(body)
        if repaired != body:
            try:
                update_book_body(book_id, repaired)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        return RedirectResponse(url=f"/ui/library/{book_id}", status_code=303)

    @app.get("/ui/library/saved", response_class=HTMLResponse, include_in_schema=False)
    def saved_passages(request: Request, catalog: str = ""):
        items = reading.overview(catalog)
        return templates.TemplateResponse(request, "library_saved.html", {"entries": items})

    @app.get("/ui/library/{book_id:path}", response_class=HTMLResponse, include_in_schema=False)
    def route_ui_library_book(request: Request, book_id: str, chapter: Optional[int] = None):
        book = get_book(book_id, include_body=True)
        if book is None:
            raise HTTPException(status_code=404, detail="Book not found")
        body = book["body"] or ""
        sections = chapter_sections(body)
        links = None
        start, end = 0, len(body)
        if chapter is not None:
            if not 1 <= chapter <= len(sections):
                raise HTTPException(404, "Chapter not found.")
            start = sections[chapter - 1][0]
            if chapter < len(sections):
                end = sections[chapter][0]
            links = {anchor: i for i, (_, _, anchor) in enumerate(sections, 1) if anchor}
            links.update(dict.fromkeys(_re.findall(r'id="([^"]+)"', body[start:end])))
        return templates.TemplateResponse(
            request,
            "library_book.html",
            {"book": book, "rendered": render_book(body[start:end], chapter_links=links)[0] if body else "",
             "sections": sections, "chapter": chapter},
        )
