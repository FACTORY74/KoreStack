# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# FastAPI application for KoreGraph — a SQLite-backed concept / relation graph store.
#
# Schema: 2 tables only — vocab (concept_id + term) and relations (subject/predicate/object concept_ids).
#
# Key endpoints:
#   GET  /status                -- health + concept/vocab/connection counts
#   GET  /ui/vocab              -- vocab management page
#   GET  /ui/connections        -- connections management page
#   GET  /ui/graph              -- graph visualization page
#   GET  /api/vocab             -- list vocab terms
#   POST /api/vocab             -- add vocab term
#   PATCH /api/vocab/{id}       -- rename vocab term
#   GET  /api/vocab/{id}        -- get term detail
#   DELETE /api/vocab/{id}      -- delete term
#   DELETE /api/concepts/{id}   -- delete concept plus touching relations
#   GET  /api/connections       -- list connections (limit/offset)
#   POST /api/connections       -- upsert connection (score accumulates)
#   PATCH /api/connections      -- update state/score
#   DELETE /api/connections     -- delete connection
#   GET  /api/search?q=         -- vocab keyword search
#   GET  /api/expand?concept_id=&depth= -- sub-graph traversal
#
# MCP tools (mounted at /mcp):
#   search_vocab    -- search vocab for concepts by keyword
#   expand_concept  -- expand a concept into its neighbourhood sub-graph
#
# Related modules:
#   - app/config.py     -- cfg (host, port, data_dir)
#   - app/database.py   -- all DB operations
# MARK: FUNCTIONS
# Primary types: VocabCreate, VocabRename, VocabMergeIn, ConnectionUpsert, ConnectionPatch, ConnectionKey, ConnectionByName, CsvImportBody, ProcessingRunBody.
# Function inventory:
# - _lifespan: Implements the  lifespan operation for this module.
# - _request_ui_prefix: Implements the  request ui prefix operation for this module.
# - graph_connection_search_vocab: Implements the graph connection search vocab operation for this module.
# - graph_connection_expand_concept: Implements the graph connection expand concept operation for this module.
# - graph_connection_expand_concept_by_term: Implements the graph connection expand concept by term operation for this module.
# - graph_connection_create: Implements the graph connection create operation for this module.
# - graph_connection_list: Implements the graph connection list operation for this module.
# - graph_connection_delete: Implements the graph connection delete operation for this module.
# - graph_connection_create_many: Implements the graph connection create many operation for this module.
# - serve_local_static_asset: Serves local static asset for this module.
# - route_status: Implements the route status operation for this module.
# - route_root: Implements the route root operation for this module.
# - route_ui: Implements the route ui operation for this module.
# - route_ui_relations_redirect: Implements the route ui relations redirect operation for this module.
# - route_ui_connections: Implements the route ui connections operation for this module.
# - route_ui_graph: Implements the route ui graph operation for this module.
# - route_ui_vocab: Implements the route ui vocab operation for this module.
# - _get_csv_dir: Implements the  get csv dir operation for this module.
# - _resolve_csv_path: Implements the  resolve csv path operation for this module.
# - api_list_connections: Implements the api list connections operation for this module.
# - api_upsert_connection: Implements the api upsert connection operation for this module.
# - api_patch_connection: Implements the api patch connection operation for this module.
# - api_delete_connection: Implements the api delete connection operation for this module.
# - api_upsert_connection_by_name: Implements the api upsert connection by name operation for this module.
# - api_batch_upsert_connection_by_name: Implements the api batch upsert connection by name operation for this module.
# - api_csv_export: Implements the api csv export operation for this module.
# - api_csv_import: Implements the api csv import operation for this module.
# - api_search: Implements the api search operation for this module.
# - api_expand: Implements the api expand operation for this module.
# - api_expand_by_term: Implements the api expand by term operation for this module.
# - api_list_vocab: Implements the api list vocab operation for this module.
# - api_add_vocab: Implements the api add vocab operation for this module.
# - api_rename_vocab: Implements the api rename vocab operation for this module.
# - api_get_vocab: Implements the api get vocab operation for this module.
# - api_delete_vocab: Implements the api delete vocab operation for this module.
# - api_delete_concept: Implements the api delete concept operation for this module.
# - api_merge_vocab: Implements the api merge vocab operation for this module.
# - api_unmerge_vocab: Implements the api unmerge vocab operation for this module.
# - _get_scripts_dir: Implements the  get scripts dir operation for this module.
# - _list_processing_scripts: Implements the  list processing scripts operation for this module.
# - route_ui_processing: Implements the route ui processing operation for this module.
# - api_processing_scripts: Implements the api processing scripts operation for this module.
# - api_processing_run: Implements the api processing run operation for this module.
# - _monitor: Implements the  monitor operation for this module.
# - api_processing_log: Implements the api processing log operation for this module.
# - api_processing_stop: Implements the api processing stop operation for this module.
# ====================================================================================================
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

_KORECOMMON_PARENT = next((parent for parent in Path(__file__).resolve().parents if (parent / "KoreCommon").is_dir()), None)
if _KORECOMMON_PARENT is not None and str(_KORECOMMON_PARENT) not in sys.path:
    sys.path.insert(0, str(_KORECOMMON_PARENT))

from KoreCommon.service_app import register_suite_shell_routes
from KoreCommon.skill_registration import start_manifest_registration
from KoreCommon.skill_service import register_skill_invocation_routes
from KoreCommon.suite_paths import get_suite_urls_map
from app.config import cfg
from app.csv_io import export_connections, import_connections
from app.database import (
    add_vocab_term,
    count_relations,
    delete_concept,
    delete_connection_by_name,
    delete_relation,
    delete_vocab_term,
    expand_by_term,
    expand_concept,
    get_status,
    get_vocab_detail,
    init_db,
    list_relations,
    list_vocab,
    merge_vocab_term,
    rename_vocab_term,
    unmerge_vocab_term,
    update_relation_state_score,
    upsert_connection_by_name,
    upsert_relation,
)

LOG = logging.getLogger("koredata.graph")

# ---------------------------------------------------------------------------
# MARK: Setup
# ---------------------------------------------------------------------------

_GRAPH_UI_ROOT = Path(
    os.environ.get(
        "KORE_KOREGRAPH_UI_DIR",
        str(Path(__file__).resolve().parents[3] / "KoreUI" / "KoreData" / "KoreGraph"),
    )
).resolve()
TEMPLATES_DIR = Path(
    os.environ.get(
        "KORE_KOREGRAPH_TEMPLATES_DIR",
        str(_GRAPH_UI_ROOT / "templates"),
    )
).resolve()
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

_UI_ELEMENTS_ASSETS = Path(
    os.environ.get(
        "KORE_UIELEMENTS_ASSETS_DIR",
        str(Path(__file__).resolve().parents[3] / "KoreUI" / "UIElements" / "assets"),
    )
).resolve()
_STATIC_DIR = Path(
    os.environ.get(
        "KORE_KOREGRAPH_STATIC_DIR",
        str(_GRAPH_UI_ROOT / "static"),
    )
).resolve()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    threading.Thread(
        target = init_db,
        daemon = True,
        name   = "koregraph-startup-warm",
    ).start()
    start_manifest_registration(
        Path(__file__).resolve().parent.parent / "skill_registration.json",
        service_base_url=f"http://{cfg['host']}:{cfg['port']}",
        logger_name=__name__,
    )
    yield


app = FastAPI(
    title="KoreGraph",
    description="Concept / connection knowledge graph store for KoreData",
    lifespan=_lifespan,
)
register_suite_shell_routes(
    app,
    service_key            = "koregraph",
    service_label          = "KoreGraph",
    ui_elements_assets_dir = _UI_ELEMENTS_ASSETS,
)


def _request_ui_prefix(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-prefix") or "").strip()
    if not forwarded:
        return ""
    return forwarded if forwarded.startswith("/") else f"/{forwarded}"


# ---------------------------------------------------------------------------
# MARK: REGISTERED SKILLS
# ---------------------------------------------------------------------------

def graph_connection_search_vocab(q: str, limit: int = 20) -> list[dict]:
    """Return matching vocab terms with concept_id, term, alias_count."""
    if not q or not q.strip():
        return []
    return list_vocab(q=q.strip(), limit=min(limit, 100))


def graph_connection_expand_concept(concept_id: int, depth: int = 1, min_score: int = 0) -> dict:
    """Return {nodes: [...], edges: [...]} for the sub-graph around concept_id."""
    depth = max(1, min(depth, 4))
    return expand_concept(concept_id, depth=depth, min_score=min_score)


def graph_connection_expand_concept_by_term(term: str, depth: int = 1, min_score: int = 0) -> dict:
    """String-based expand. Returns {query, matched, nodes, edges}."""
    depth = max(1, min(depth, 4))
    return expand_by_term(term=term, depth=depth, min_score=min_score)


def graph_connection_create(
    start: str,
    connection: str,
    end: str,
    state: int = 0,
    score: int = 1,
) -> dict:
    """Create/reinforce a (start, connection, end) triple by string name."""
    return upsert_connection_by_name(
        start=start, connection=connection, end=end, state=state, score=score
    )



def graph_connection_list(
    limit: int = 100,
    offset: int = 0,
    state: Optional[int] = None,
) -> dict:
    """Return a batch of connections with resolved names."""
    limit = max(1, min(500, limit))
    items = list_relations(limit=limit, offset=offset, state=state)
    total = count_relations(state=state)
    return {"total": total, "offset": offset, "limit": limit, "items": items}


def graph_connection_delete(start: str, connection: str, end: str) -> dict:
    """Delete a (start, connection, end) triple by string names."""
    ok = delete_connection_by_name(start=start, connection=connection, end=end)
    return {"deleted": ok, "start": start, "connection": connection, "end": end}


def graph_connection_create_many(connections: list[dict]) -> dict:
    """Batch create/reinforce (start, connection, end) triples by string name."""
    accepted = []
    errors   = []
    for i, c in enumerate(connections):
        try:
            result = upsert_connection_by_name(
                start=c["start"],
                connection=c["connection"],
                end=c["end"],
                state=c.get("state", 0),
                score=c.get("score", 1),
            )
            accepted.append(result)
        except Exception as exc:
            errors.append({"index": i, "item": c, "error": str(exc)})
    return {"accepted": len(accepted), "errors": errors, "connections": accepted}


def graph_connection_import_library_book(
    book_id: str,
    library_base_url: str = "",
    chunk_size: int = 16000,
    max_chunks: int = 500,
) -> dict:
    """Extract simple factual relations from every chunk of a KoreLibrary book."""
    cleaned_book_id = str(book_id or "").strip()
    library_base_url = library_base_url or get_suite_urls_map().get("korelibrary")
    parsed_base_url = urllib.parse.urlparse(str(library_base_url or "").strip())
    if not cleaned_book_id:
        raise ValueError("book_id must not be empty")
    if parsed_base_url.scheme not in {"http", "https"} or not parsed_base_url.netloc:
        raise ValueError("library_base_url must be an absolute HTTP(S) URL")
    if not 1 <= chunk_size <= 100000:
        raise ValueError("chunk_size must be between 1 and 100000")
    if not 1 <= max_chunks <= 5000:
        raise ValueError("max_chunks must be between 1 and 5000")

    pattern = re.compile(
        r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\s+"
        r"(discovered|invented|proposed|developed|founded|established|proved|disproved|"
        r"wrote|described|calculated|measured|introduced|studied|applied|created|derived|"
        r"formulated|demonstrated|showed)\s+"
        r"(?:(?:the|a|an|his|her|its|that|how)\s+)?"
        r"([A-Za-z][a-z]{2,}(?:\s+(?:of\s+)?[a-z]{2,}){0,3})"
    )
    base_url = parsed_base_url.geturl().rstrip("/")
    encoded_book_id = urllib.parse.quote(cleaned_book_id, safe="")
    offset = 0
    connections: dict[tuple[str, str, str], dict] = {}
    chunks_processed = 0

    while True:
        if chunks_processed >= max_chunks:
            raise RuntimeError(f"Book import exceeded max_chunks={max_chunks}")
        query = urllib.parse.urlencode({"offset": offset, "length": chunk_size})
        url = f"{base_url}/books/{encoded_book_id}/chunk?{query}"
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                data = json.loads(response.read().decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"Failed to fetch book chunk {chunks_processed}: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("chunk"), str):
            raise RuntimeError(f"Invalid response for book chunk {chunks_processed}")
        for subject, predicate, target in pattern.findall(data["chunk"]):
            key = (subject.casefold(), predicate.casefold(), target.casefold())
            connections[key] = {"start": subject, "connection": predicate, "end": target}
        chunks_processed += 1
        if not data.get("has_more"):
            break
        next_offset = data.get("next_offset")
        if not isinstance(next_offset, int) or next_offset <= offset:
            raise RuntimeError(f"Invalid next_offset after book chunk {chunks_processed - 1}")
        offset = next_offset

    result = graph_connection_create_many(list(connections.values()))
    if result["errors"]:
        raise RuntimeError(f"Graph import rejected {len(result['errors'])} connection(s)")
    return {
        "book_id": cleaned_book_id,
        "chunks_processed": chunks_processed,
        "unique_connections": len(connections),
        "submitted": result["accepted"],
    }


register_skill_invocation_routes(
    app,
    {
        "graph_connection_search_vocab": graph_connection_search_vocab,
        "graph_connection_expand_concept": graph_connection_expand_concept,
        "graph_connection_expand_concept_by_term": graph_connection_expand_concept_by_term,
        "graph_connection_create": graph_connection_create,
        "graph_connection_list": graph_connection_list,
        "graph_connection_delete": graph_connection_delete,
        "graph_connection_create_many": graph_connection_create_many,
        "graph_connection_import_library_book": graph_connection_import_library_book,
    },
)


@app.get("/static/{asset_path:path}", include_in_schema=False)
def serve_local_static_asset(asset_path: str):
    candidate = (_STATIC_DIR / asset_path).resolve()
    if candidate != _STATIC_DIR and _STATIC_DIR not in candidate.parents:
        raise HTTPException(status_code=404, detail="Asset not found")
    if not candidate.exists() or not candidate.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    return FileResponse(str(candidate), headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# MARK: Status
# ---------------------------------------------------------------------------

@app.get("/status", summary="Service health and graph statistics")
def route_status():
    return get_status()


# ---------------------------------------------------------------------------
# MARK: Navigation
# ---------------------------------------------------------------------------

@app.get("/", include_in_schema=False)
def route_root():
    return RedirectResponse("/ui/vocab")


@app.get("/ui", include_in_schema=False)
def route_ui():
    return RedirectResponse("/ui/vocab")


# ---------------------------------------------------------------------------
# MARK: UI — Connections
# ---------------------------------------------------------------------------

_STATE_LABELS = {0: "proposed", 1: "active", 2: "deprecated", 3: "rejected", 4: "pasttense"}


@app.get("/ui/relations", include_in_schema=False)
def route_ui_relations_redirect():
    return RedirectResponse("/ui/connections")


@app.get("/ui/connections", include_in_schema=False)
def route_ui_connections(request: Request, state: Optional[int] = None,
                         concept_id: Optional[int] = None,
                         page: int = 1, page_size: int = 50):
    page = max(1, page)
    page_size = max(10, min(200, page_size))
    offset = (page - 1) * page_size
    total = count_relations(state=state, concept_id=concept_id)
    connections = list_relations(limit=page_size, offset=offset, state=state, concept_id=concept_id)
    total_pages = max(1, (total + page_size - 1) // page_size)
    request_prefix = _request_ui_prefix(request)
    return templates.TemplateResponse(
        request,
        "connections.html",
        {
            "connections": connections,
            "state": state,
            "concept_id": concept_id,
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
            "state_labels": _STATE_LABELS,
            "_pfx": request_prefix,
        },
    )


# ---------------------------------------------------------------------------
# MARK: UI — Graph
# ---------------------------------------------------------------------------

@app.get("/ui/graph", include_in_schema=False)
def route_ui_graph(request: Request):
    request_prefix = _request_ui_prefix(request)
    return templates.TemplateResponse(
        request,
        "graph.html",
        {"_pfx": request_prefix},
    )


# ---------------------------------------------------------------------------
# MARK: UI — Vocab
# ---------------------------------------------------------------------------

@app.get("/ui/vocab", include_in_schema=False)
def route_ui_vocab(request: Request):
    request_prefix = _request_ui_prefix(request)
    return templates.TemplateResponse(
        request,
        "vocab.html",
        {"_pfx": request_prefix},
    )


# ---------------------------------------------------------------------------
# MARK: Pydantic models
# ---------------------------------------------------------------------------

class VocabCreate(BaseModel):
    term: str


class VocabRename(BaseModel):
    term: str


class VocabMergeIn(BaseModel):
    target_id: int


class ConnectionUpsert(BaseModel):
    start_concept_id: int
    connection_concept_id: int
    end_concept_id: int
    state: int = 0
    score: int = 0


class ConnectionPatch(BaseModel):
    start_concept_id: int
    connection_concept_id: int
    end_concept_id: int
    state: Optional[int] = None
    score: Optional[int] = None


class ConnectionKey(BaseModel):
    start_concept_id: int
    connection_concept_id: int
    end_concept_id: int


class ConnectionByName(BaseModel):
    start: str
    connection: str
    end: str
    state: int = 0
    score: int = 1


class CsvImportBody(BaseModel):
    filename: str = "connections.csv"


def _get_csv_dir() -> Path:
    csv_dir = Path(cfg["data_dir"]).resolve() / "csv"
    csv_dir.mkdir(parents=True, exist_ok=True)
    return csv_dir


def _resolve_csv_path(filename: str) -> Path:
    cleaned   = (filename or "").strip()
    csv_dir   = _get_csv_dir()
    candidate = (csv_dir / cleaned).resolve()
    if not cleaned:
        raise HTTPException(status_code=400, detail="filename must not be empty")
    if candidate != csv_dir and csv_dir not in candidate.parents:
        raise HTTPException(status_code=400, detail="Invalid filename")
    if candidate.suffix.lower() != ".csv":
        raise HTTPException(status_code=400, detail="filename must end with .csv")
    return candidate


# ---------------------------------------------------------------------------
# MARK: API — Connections
# ---------------------------------------------------------------------------

@app.get("/api/connections", summary="List connections (limit/offset)")
def api_list_connections(state: Optional[int] = None, concept_id: Optional[int] = None,
                         limit: int = 100, offset: int = 0):
    limit = max(1, min(500, limit))
    return {
        "total": count_relations(state=state, concept_id=concept_id),
        "items": list_relations(limit=limit, offset=offset, state=state, concept_id=concept_id),
    }


@app.post("/api/connections", summary="Upsert a connection (score accumulates on conflict)", status_code=201)
def api_upsert_connection(body: ConnectionUpsert):
    try:
        return upsert_relation(
            subject_concept_id=body.start_concept_id,
            predicate_concept_id=body.connection_concept_id,
            object_concept_id=body.end_concept_id,
            state=body.state,
            score=body.score,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch("/api/connections", summary="Update connection state and/or score")
def api_patch_connection(body: ConnectionPatch):
    result = update_relation_state_score(
        subject_concept_id=body.start_concept_id,
        predicate_concept_id=body.connection_concept_id,
        object_concept_id=body.end_concept_id,
        state=body.state,
        score=body.score,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Connection not found")
    return result


@app.delete("/api/connections", summary="Delete a connection")
def api_delete_connection(body: ConnectionKey):
    if not delete_relation(body.start_concept_id, body.connection_concept_id, body.end_concept_id):
        raise HTTPException(status_code=404, detail="Connection not found")
    return {"ok": True}


@app.post("/api/connections/by-name", summary="Create/reinforce a connection by string name", status_code=201)
def api_upsert_connection_by_name(body: ConnectionByName):
    try:
        return upsert_connection_by_name(
            start=body.start,
            connection=body.connection,
            end=body.end,
            state=body.state,
            score=body.score,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/connections/by-name/batch", summary="Batch create/reinforce connections by string name", status_code=201)
def api_batch_upsert_connection_by_name(body: list[ConnectionByName]):
    accepted = []
    errors   = []
    for i, c in enumerate(body):
        try:
            result = upsert_connection_by_name(
                start=c.start,
                connection=c.connection,
                end=c.end,
                state=c.state,
                score=c.score,
            )
            accepted.append(result)
        except Exception as exc:
            errors.append({"index": i, "item": c.model_dump(), "error": str(exc)})
    return {"accepted": len(accepted), "errors": errors}


@app.post("/api/csv/export", summary="Export graph connections to CSV")
def api_csv_export(filename: str = "connections.csv", include_state_score: bool = False):
    csv_path  = _resolve_csv_path(filename)
    row_count = export_connections(csv_path, include_state_score=include_state_score)
    return {
        "ok":                  True,
        "filename":            csv_path.name,
        "path":                str(csv_path),
        "rows":                row_count,
        "include_state_score": include_state_score,
    }


@app.post("/api/csv/import", summary="Import graph connections from CSV")
def api_csv_import(body: CsvImportBody):
    csv_path = _resolve_csv_path(body.filename)
    LOG.info("CSV import started file=%s path=%s", csv_path.name, csv_path)
    try:
        result = import_connections(csv_path)
    except ValueError as exc:
        LOG.warning("CSV import rejected file=%s error=%s", csv_path.name, exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        LOG.exception("CSV import failed file=%s", csv_path.name)
        raise
    if result.get("error"):
        LOG.warning("CSV import file error file=%s error=%s", csv_path.name, result["error"])
        raise HTTPException(status_code=404, detail=str(result["error"]))
    LOG.info(
        "CSV import completed file=%s imported=%s updated=%s skipped=%s imported_with_metadata=%s",
        csv_path.name,
        result.get("imported", 0),
        result.get("updated", 0),
        result.get("skipped", 0),
        result.get("imported_with_metadata", 0),
    )
    return {
        "ok":       True,
        "filename": csv_path.name,
        "path":     str(csv_path),
        **result,
    }


# ---------------------------------------------------------------------------
# MARK: API — Search + expand
# ---------------------------------------------------------------------------

@app.get("/api/search", summary="Search vocab by keyword")
def api_search(q: str, limit: int = 20):
    if not q or not q.strip():
        raise HTTPException(status_code=400, detail="Query must not be empty")
    limit = max(1, min(100, limit))
    return list_vocab(q=q.strip(), limit=limit)


@app.get("/api/expand", summary="Expand concept sub-graph by depth")
def api_expand(concept_id: int, depth: int = 1, min_score: int = 0):
    depth = max(1, min(depth, 4))
    return expand_concept(concept_id, depth=depth, min_score=min_score)


@app.get("/api/expand-by-term", summary="Expand concept neighbourhood by string term")
def api_expand_by_term(q: str, depth: int = 1, min_score: int = 0):
    if not q or not q.strip():
        raise HTTPException(status_code=400, detail="Query must not be empty")
    depth = max(1, min(depth, 4))
    return expand_by_term(term=q.strip(), depth=depth, min_score=min_score)


# ---------------------------------------------------------------------------
# MARK: API — Vocab
# ---------------------------------------------------------------------------

@app.get("/api/vocab", summary="List vocab terms")
def api_list_vocab(q: Optional[str] = None, limit: int = 100000):
    limit = max(1, min(100000, limit))
    return list_vocab(q=q or None, limit=limit)


@app.post("/api/vocab", summary="Add a vocab term", status_code=201)
def api_add_vocab(body: VocabCreate):
    try:
        return add_vocab_term(body.term)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.patch("/api/vocab/{vocab_id}", summary="Rename a vocab term")
def api_rename_vocab(vocab_id: int, body: VocabRename):
    try:
        result = rename_vocab_term(vocab_id, body.term)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Vocab term not found")
    return result


@app.get("/api/vocab/{vocab_id}", summary="Get vocab term detail")
def api_get_vocab(vocab_id: int):
    d = get_vocab_detail(vocab_id)
    if d is None:
        raise HTTPException(status_code=404, detail="Vocab term not found")
    return d


@app.delete("/api/vocab/{vocab_id}", summary="Delete a vocab term")
def api_delete_vocab(vocab_id: int):
    if not delete_vocab_term(vocab_id):
        raise HTTPException(status_code=404, detail="Vocab term not found")
    return {"ok": True}


@app.delete("/api/concepts/{concept_id}", summary="Delete a concept and every relation that references it")
def api_delete_concept(concept_id: int):
    result = delete_concept(concept_id)
    if not result.get("deleted"):
        raise HTTPException(status_code=404, detail="Concept not found")
    return result


@app.post("/api/vocab/{vocab_id}/merge", summary="Merge term as alias of another concept")
def api_merge_vocab(vocab_id: int, body: VocabMergeIn):
    try:
        result = merge_vocab_term(vocab_id, body.target_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Vocab term not found")
    return result


@app.delete("/api/vocab/{vocab_id}/merge", summary="Split term off from its alias group")
def api_unmerge_vocab(vocab_id: int):
    try:
        result = unmerge_vocab_term(vocab_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Vocab term not found")
    return result


# ---------------------------------------------------------------------------
# MARK: Processing — job runner for datacontrol/koredata/Graph/ scripts
# ---------------------------------------------------------------------------

# In-memory single-job tracker (one script at a time).
_proc_job: dict = {
    "process":    None,   # subprocess.Popen | None
    "script_id":  None,
    "script":     None,   # display name
    "log_path":   None,   # str path to log file
    "start_time": None,   # float (time.time())
    "exit_code":  None,   # int | None while running
}
_proc_lock = threading.Lock()


def _get_scripts_dir() -> Path:
    d = Path(cfg.get("scripts_dir", "")).resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _list_processing_scripts() -> list[dict]:
    """Discover scripts by scanning scripts_dir for companion .json descriptor files."""
    d = _get_scripts_dir()
    results = []
    for jf in sorted(d.glob("*.json")):
        try:
            with open(jf, encoding="utf-8-sig") as f:
                info = json.load(f)
            script_file = info.get("script", "")
            if not script_file:
                continue
            script_path = (d / script_file).resolve()
            # Ensure script is inside scripts_dir (no traversal)
            if d not in script_path.parents and script_path.parent != d:
                continue
            if not script_path.exists():
                continue
            info.setdefault("id", jf.stem)
            info.setdefault("name", jf.stem)
            info.setdefault("args", [])
            results.append(info)
        except (OSError, ValueError, TypeError, AttributeError):
            logging.exception("Cannot read processing descriptor %s", jf)
    return results


@app.get("/ui/processing", include_in_schema=False)
def route_ui_processing(request: Request):
    request_prefix = _request_ui_prefix(request)
    return templates.TemplateResponse(
        request,
        "processing.html",
        {
            "_pfx":        request_prefix,
            "scripts_dir": str(_get_scripts_dir()),
        },
    )


@app.get("/api/processing/scripts", summary="List available processing scripts")
def api_processing_scripts():
    return _list_processing_scripts()


class ProcessingRunBody(BaseModel):
    script_id: str
    args: dict = {}


@app.post("/api/processing/run", summary="Launch a processing script")
def api_processing_run(body: ProcessingRunBody):
    # Validate script_id — only alphanumeric + underscores/hyphens
    import re as _re
    if not _re.match(r'^[\w\-]+$', body.script_id):
        raise HTTPException(status_code=400, detail="Invalid script_id")

    with _proc_lock:
        proc = _proc_job["process"]
        if proc is not None and proc.poll() is None:
            raise HTTPException(status_code=409, detail="A job is already running")

        scripts = _list_processing_scripts()
        script_info = next((s for s in scripts if s["id"] == body.script_id), None)
        if script_info is None:
            raise HTTPException(status_code=404, detail="Script not found")

        d = _get_scripts_dir()
        script_path = (d / script_info["script"]).resolve()
        if d not in script_path.parents and script_path.parent != d:
            raise HTTPException(status_code=400, detail="Invalid script path")
        if not script_path.exists():
            raise HTTPException(status_code=404, detail="Script file not found")

        # Build argv from args dict
        import sys as _sys
        argv = [_sys.executable, str(script_path)]
        for flag, val in body.args.items():
            if not _re.match(r'^--[\w\-]+$', flag):
                continue  # skip malformed flags silently
            if val is True:
                argv.append(flag)
            elif val is not False and val is not None and str(val) != "":
                argv.extend([flag, str(val)])

        # Create log file
        log_dir = d / "logs"
        log_dir.mkdir(exist_ok=True)
        ts = _time.strftime("%Y%m%d_%H%M%S")
        log_path = log_dir / f"{body.script_id}_{ts}.log"

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"

        with open(log_path, "w", encoding="utf-8") as lf:
            new_proc = subprocess.Popen(
                argv,
                stdout=lf,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )

        _proc_job.update({
            "process":    new_proc,
            "script_id":  body.script_id,
            "script":     script_info.get("name", body.script_id),
            "log_path":   str(log_path),
            "start_time": _time.time(),
            "exit_code":  None,
        })

    # Background thread: write back last_run/status to JSON descriptor on completion
    def _monitor(proc=new_proc, script_id=body.script_id, lp=str(log_path)):
        proc.wait()
        ec = proc.returncode
        _proc_job["exit_code"] = ec
        jf = _get_scripts_dir() / f"{script_id}.json"
        try:
            with open(jf, encoding="utf-8") as f:
                desc = json.load(f)
            desc["last_run"]    = _time.strftime("%Y-%m-%d %H:%M:%S")
            desc["last_status"] = "ok" if ec == 0 else f"error ({ec})"
            _scripts_dir = _get_scripts_dir()
            try:
                desc["last_log"] = str(Path(lp).relative_to(_scripts_dir))
            except ValueError:
                desc["last_log"] = lp
            with open(jf, "w", encoding="utf-8") as f:
                json.dump(desc, f, indent=2)
        except (OSError, ValueError, TypeError):
            logging.exception("Cannot update processing descriptor %s", jf)

    threading.Thread(target=_monitor, daemon=True).start()

    return {"ok": True, "log_path": str(log_path)}


@app.get("/api/processing/log", summary="Poll for new log lines from running/last job")
def api_processing_log(cursor: int = 0):
    job = _proc_job
    proc = job["process"]

    running = proc is not None and proc.poll() is None
    exit_code = None
    if proc is not None and proc.poll() is not None:
        exit_code = proc.returncode
    if exit_code is None:
        exit_code = job["exit_code"]

    elapsed_str = ""
    if job["start_time"]:
        secs = int(_time.time() - job["start_time"])
        elapsed_str = f"{secs // 60}m{secs % 60:02d}s"

    lines: list[str] = []
    new_cursor = cursor
    if job["log_path"]:
        try:
            with open(job["log_path"], "rb") as f:
                f.seek(cursor)
                chunk = f.read(65536)
            if chunk:
                new_cursor = cursor + len(chunk)
                lines = chunk.decode("utf-8", errors="replace").splitlines()
        except (FileNotFoundError, OSError):
            pass

    return {
        "running":    running,
        "exit_code":  exit_code,
        "script":     job.get("script"),
        "script_id":  job.get("script_id"),
        "elapsed":    elapsed_str,
        "cursor":     new_cursor,
        "lines":      lines,
    }


@app.post("/api/processing/stop", summary="Stop the currently running processing job")
def api_processing_stop():
    proc = _proc_job["process"]
    if proc is None or proc.poll() is not None:
        raise HTTPException(status_code=400, detail="No running job")
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    return {"ok": True}
