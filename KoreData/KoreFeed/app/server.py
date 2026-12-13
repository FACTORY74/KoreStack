# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# FastAPI application for KoreFeed — RSS/Atom feed aggregator.
#
# Provides REST API and Jinja2 web UI for managing feed subscriptions and browsing
# article entries.  Feed polling is handled by the background ingest scheduler.
#
# Key endpoints:
#   GET  /api/feeds           -- list all feed subscriptions
#   POST /api/feeds           -- add a new feed
#   DELETE /api/feeds/{id}    -- remove a feed
#   GET  /api/entries?domain= -- paginated entry listing by domain
#   GET  /api/incoming-entries -- append-only, cross-domain intake ledger
#   GET  /api/search?q=       -- full-text article search
#   GET  /                    -- web UI feed dashboard
#
# Related modules:
#   - app/database.py      -- all DB operations
#   - app/ingest.py        -- background RSS polling scheduler
#   - app/feed_manager.py  -- feed JSON configuration file I/O
#   - app/config.py        -- cfg (host, port, data_dir)
# MARK: FUNCTIONS
# Primary types: FeedCreate, FeedUpdate, EntryContentBody, AgeSettingsBody.
# Function inventory:
# - _warm_feed_domains: Implements the  warm feed domains operation for this module.
# - _lifespan: Implements the  lifespan operation for this module.
# - api_status: Implements the api status operation for this module.
# - _http_exception_handler: Implements the  http exception handler operation for this module.
# - _generic_exception_handler: Implements the  generic exception handler operation for this module.
# - api_list_feeds: Implements the api list feeds operation for this module.
# - api_add_feed: Implements the api add feed operation for this module.
# - api_remove_feed: Implements the api remove feed operation for this module.
# - api_update_feed: Implements the api update feed operation for this module.
# - api_list_domains: Implements the api list domains operation for this module.
# - api_create_domain: Implements the api create domain operation for this module.
# - api_delete_domain: Implements the api delete domain operation for this module.
# - api_rename_domain: Implements the api rename domain operation for this module.
# - api_set_domain_enabled: Implements the api set domain enabled operation for this module.
# - api_get_incoming_entries: Implements the api get incoming entries operation for this module.
# - api_get_entries: Implements the api get entries operation for this module.
# - api_get_entry: Implements the api get entry operation for this module.
# - api_delete_entry: Implements the api delete entry operation for this module.
# - api_update_entry_content: Implements the api update entry content operation for this module.
# - api_delete_entries: Implements the api delete entries operation for this module.
# - api_bulk_delete_entries: Implements the api bulk delete entries operation for this module.
# - api_search: Implements the api search operation for this module.
# - api_update_feed_rate: Implements the api update feed rate operation for this module.
# - api_trigger_feed: Implements the api trigger feed operation for this module.
# - api_get_age_settings: Implements the api get domain limit settings operation for this module.
# - api_set_age_settings: Implements the api set domain limit settings operation for this module.
# - api_feed_counts: Implements the api feed counts operation for this module.
# - api_purge_outside_calendar: Implements the api purge outside calendar operation for this module.
# ====================================================================================================
from contextlib import asynccontextmanager
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse
from pydantic import BaseModel, HttpUrl

_KORECOMMON_PARENT = next((parent for parent in Path(__file__).resolve().parents if (parent / "KoreCommon").is_dir()), None)
if _KORECOMMON_PARENT is not None and str(_KORECOMMON_PARENT) not in sys.path:
    sys.path.insert(0, str(_KORECOMMON_PARENT))

from KoreCommon.service_app import register_suite_shell_routes
from KoreCommon.skill_registration import start_manifest_registration
from KoreCommon.skill_service import register_skill_invocation_routes
from app.config import cfg
from app.endpoint_ui import register_feed_ui
from app.database import (
    FeedDatabaseError,
    delete_domain_db,
    delete_entries_by_feed,
    delete_entries_by_ids,
    delete_entries_older_than,
    delete_entries_outside_calendar,
    delete_entries_over_limit,
    delete_entry,
    get_domain_age_settings,
    get_entries,
    get_entry,
    get_feed_counts,
    get_incoming_entries,
    init_db,
    search_entries_detailed,
    set_domain_age_settings,
    update_entry_page_text,
)
from app.feed_manager import (
    add_feed,
    create_domain,
    delete_domain_feeds,
    get_feed,
    list_feed_domains,
    load_feeds,
    remove_orphaned_temp_files,
    remove_feed,
    rename_domain,
    set_domain_enabled,
    sync_domain_spec,
    update_feed,
    update_feed_rate,
    update_domain_age_settings_spec,
    validate_domain_name,
)
from app.ingest import get_runtime_status, schedule_feeds, start_scheduler, stop_scheduler, trigger_immediate
from app.overview import get_feed_overview, invalidate_feed_overview


LOG = logging.getLogger("korefeed.server")


def _warm_feed_domains() -> None:
    removed_temp_files = remove_orphaned_temp_files()
    if removed_temp_files:
        LOG.info("Removed %s stale feed temporary file(s)", removed_temp_files)
    load_feeds()
    for _domain in list_feed_domains():
        try:
            validate_domain_name(_domain)
        except ValueError:
            continue
        sync_domain_spec(_domain)
        init_db(_domain)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    threading.Thread(
        target = _warm_feed_domains,
        daemon = True,
        name   = "korefeed-startup-warm",
    ).start()
    threading.Thread(
        target = start_scheduler,
        daemon = True,
        name   = "korefeed-scheduler-startup",
    ).start()
    start_manifest_registration(
        Path(__file__).resolve().parent.parent / "skill_registration.json",
        service_base_url=f"http://{cfg['host']}:{cfg['port']}",
        logger_name=__name__,
    )
    yield
    stop_scheduler()
    from app.database import release_all_cached_connections
    release_all_cached_connections()


app = FastAPI(
    title="MiniFeed",
    description="RSS ingest server for LLM agents",
    lifespan=_lifespan,
)

register_feed_ui(app)

_UI_ELEMENTS_ASSETS = Path(
    os.environ.get(
        "KORE_UIELEMENTS_ASSETS_DIR",
        str(Path(__file__).resolve().parents[3] / "KoreUI" / "UIElements" / "assets"),
    )
).resolve()
register_suite_shell_routes(
    app,
    service_key            = "korefeed",
    service_label          = "KoreFeed",
    ui_elements_assets_dir = _UI_ELEMENTS_ASSETS,
)

# ---------------------------------------------------------------------------
# Exception handlers
# ---------------------------------------------------------------------------

@app.get("/status", tags=["meta"])
def api_status():
    """Health check used by KoreDataGateway."""
    overview = get_feed_overview()
    return {
        "status":        "ok",
        "service":       "KoreFeed",
        "total_domains": overview["total_domains"],
        "total_feeds":   overview["total_feeds"],
        "total_entries": overview["total_entries"],
        "runtime":       get_runtime_status(),
    }


@app.exception_handler(HTTPException)
async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
    return await http_exception_handler(request, exc)


@app.exception_handler(Exception)
async def _generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={"detail": f"{type(exc).__name__}: {exc}"},
    )


# ---------------------------------------------------------------------------
# REST API
# ---------------------------------------------------------------------------


class FeedCreate(BaseModel):
    domain: str
    name: str
    url: HttpUrl
    update_rate: int = 60  # minutes
    feed_type: str = "rss"


@app.get("/api/feeds", tags=["feeds"])
def api_list_feeds():
    """Return all configured RSS feeds."""
    return get_feed_overview()["all_feeds"]


@app.post("/api/feeds", status_code=201, tags=["feeds"])
def api_add_feed(body: FeedCreate):
    """Add a new RSS feed to the inventory."""
    try:
        domain = validate_domain_name(body.domain)
        feed   = add_feed(domain, body.name, str(body.url), body.update_rate, feed_type=body.feed_type)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    init_db(domain)
    invalidate_feed_overview()
    schedule_feeds()
    trigger_immediate(feed)
    return feed


@app.delete("/api/feeds/{feed_id}", tags=["feeds"])
def api_remove_feed(feed_id: str):
    """Remove a feed from the inventory."""
    if not remove_feed(feed_id):
        raise HTTPException(status_code=404, detail="Feed not found")
    invalidate_feed_overview()
    schedule_feeds()
    return {"deleted": feed_id}


class FeedUpdate(BaseModel):
    name: str
    url: HttpUrl
    update_rate: int = 60
    feed_type: str = "rss"


@app.put("/api/feeds/{feed_id}", tags=["feeds"])
def api_update_feed(feed_id: str, body: FeedUpdate):
    """Update name, url, update_rate and type for an existing feed."""
    updated = update_feed(feed_id, body.name, str(body.url), body.update_rate, body.feed_type)
    if updated is None:
        raise HTTPException(status_code=404, detail="Feed not found")
    invalidate_feed_overview()
    schedule_feeds()
    return updated


@app.get("/api/domains", tags=["domains"])
def api_list_domains():
    """List all domains with entry counts."""
    return get_feed_overview()["domains"]


@app.post("/api/domains", status_code=201, tags=["domains"])
def api_create_domain(domain: str):
    """Create a new empty domain."""
    try:
        domain = validate_domain_name(domain)
        created = create_domain(domain)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not created:
        raise HTTPException(status_code=409, detail="Domain already exists")
    init_db(domain)
    invalidate_feed_overview()
    return {"domain": domain}


@app.delete("/api/domains/{domain}", tags=["domains"])
def api_delete_domain(domain: str):
    """Delete a domain, its feed list, and its database."""
    try:
        if domain not in {".db", "_db"}:
            domain = validate_domain_name(domain)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    deleted_feeds = delete_domain_feeds(domain)
    deleted_db    = delete_domain_db(domain)
    if not deleted_feeds and not deleted_db:
        raise HTTPException(status_code=404, detail="Domain not found")
    invalidate_feed_overview()
    schedule_feeds()
    return {"deleted": domain}


@app.post("/api/domains/{domain}/rename", tags=["domains"])
def api_rename_domain(domain: str, new_name: str):
    """Rename a domain."""
    try:
        renamed = rename_domain(domain, new_name)
    except (FileExistsError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not renamed:
        raise HTTPException(status_code=404, detail="Domain not found")
    invalidate_feed_overview()
    schedule_feeds()
    return {"renamed": new_name}


@app.post("/api/domains/{domain}/enabled", tags=["domains"])
def api_set_domain_enabled(domain: str, enabled: bool):
    """Enable or disable all feed processing for a domain."""
    try:
        updated = set_domain_enabled(domain, enabled)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Domain not found")
    invalidate_feed_overview()
    schedule_feeds()
    return {"domain": domain, "enabled": enabled}


@app.get("/api/domains/{domain}/entries", tags=["content"])
def api_get_entries(domain: str, limit: int = 50, offset: int = 0):
    """Paginated list of entries for a domain."""
    try:
        return get_entries(domain, limit=limit, offset=offset)
    except FeedDatabaseError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/incoming-entries", tags=["content"])
def api_get_incoming_entries(
    limit:  int           = 100,
    offset: int           = 0,
    since:  Optional[str] = None,
):
    """List newly accepted feed entries across every domain, newest first.

    Each receipt has a globally unique ``incoming_id`` and its UTC
    ``received_at`` timestamp.  Consumers may overlap ``since`` windows and
    de-duplicate on ``incoming_id`` for safe polling.
    """
    try:
        return get_incoming_entries(limit=limit, offset=offset, since=since)
    except FeedDatabaseError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/domains/{domain}/entries/{entry_id}", tags=["content"])
def api_get_entry(domain: str, entry_id: int):
    """Fetch a single entry by ID."""
    try:
        entry = get_entry(domain, entry_id)
    except FeedDatabaseError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if not entry:
        raise HTTPException(status_code=404, detail="Entry not found")
    return entry


@app.delete("/api/domains/{domain}/entries/{entry_id}", tags=["content"])
def api_delete_entry(domain: str, entry_id: int):
    """Delete a single entry by ID."""
    if not delete_entry(domain, entry_id):
        raise HTTPException(status_code=404, detail="Entry not found")
    return {"deleted": entry_id}


class EntryContentBody(BaseModel):
    page_text: str


@app.post("/api/domains/{domain}/entries/{entry_id}/content", tags=["content"])
def api_update_entry_content(domain: str, entry_id: int, body: EntryContentBody):
    try:
        return update_entry_page_text(domain, entry_id, body.page_text)
    except FeedDatabaseError as exc:
        message = str(exc)
        if "not found" in message.lower():
            raise HTTPException(status_code=404, detail=message) from exc
        raise HTTPException(status_code=500, detail=message) from exc


@app.delete("/api/domains/{domain}/entries", tags=["content"])
def api_delete_entries(
    domain: str,
    feed_name: Optional[str] = None,
    older_than_days: Optional[float] = None,
):
    """Bulk-delete entries by feed name or age (provide exactly one filter)."""
    if feed_name:
        count = delete_entries_by_feed(domain, feed_name)
        return {"deleted": count, "filter": "feed_name", "value": feed_name}
    if older_than_days is not None:
        if older_than_days <= 0:
            raise HTTPException(status_code=400, detail="older_than_days must be > 0")
        count = delete_entries_older_than(domain, older_than_days)
        return {"deleted": count, "filter": "older_than_days", "value": older_than_days}
    raise HTTPException(status_code=400, detail="Provide feed_name or older_than_days")


@app.post("/api/domains/{domain}/entries/bulk-delete", tags=["content"])
def api_bulk_delete_entries(domain: str, ids: list[int]):
    """Delete multiple entries by ID list."""
    count = delete_entries_by_ids(domain, ids)
    return {"deleted": count}


@app.get("/api/search", tags=["content"])
def api_search(
    q: str,
    domain: Optional[str] = None,
    limit: int = 50,
    full: bool = False,
    since: Optional[str] = None,
    until: Optional[str] = None,
):
    """Full-text search across headline and page text.

    Set full=true to include page_text in each result.
    since / until are ISO 8601 date strings (YYYY-MM-DD) applied against the
    entry published date.  Either or both may be omitted.
    """
    results, failed_domains = search_entries_detailed(
        domain=domain or None,
        query=q,
        limit=limit,
        include_body=full,
        since=since,
        until=until,
    )
    headers: dict[str, str] = {}
    if failed_domains:
        failed_names = [item.get("domain", "") for item in failed_domains if item.get("domain")]
        headers["X-Kore-Failed-Domain-Count"] = str(len(failed_domains))
        headers["X-Kore-Failed-Domains"]      = ",".join(failed_names)
    return JSONResponse(content=results, headers=headers)


# ---------------------------------------------------------------------------
# Additional API endpoints (used by KoreDataGateway)
# ---------------------------------------------------------------------------


@app.patch("/api/feeds/{feed_id}/rate", tags=["feeds"])
def api_update_feed_rate(feed_id: str, minutes: int):
    if minutes < 1:
        raise HTTPException(status_code=400, detail="minutes must be >= 1")
    if not update_feed_rate(feed_id, minutes):
        raise HTTPException(status_code=404, detail="Feed not found")
    schedule_feeds()
    return {"ok": True, "update_rate": minutes}


@app.post("/api/feeds/{feed_id}/trigger", tags=["feeds"])
def api_trigger_feed(feed_id: str):
    """Manually trigger an immediate fetch for a feed."""
    feed = get_feed(feed_id)
    if not feed:
        raise HTTPException(status_code=404, detail="Feed not found")
    trigger_immediate(feed)
    return {"triggered": feed_id}


@app.get("/api/domains/{domain}/age-settings", tags=["domains"])
def api_get_age_settings(domain: str):
    """Get entry age/date and maximum-entry settings for a domain."""
    sync_domain_spec(domain)
    return get_domain_age_settings(domain)


class AgeSettingsBody(BaseModel):
    mode: str
    days: Optional[int] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    max_entries_enabled: bool = False
    max_entries: Optional[int] = None


@app.post("/api/domains/{domain}/age-settings", tags=["domains"])
def api_set_age_settings(domain: str, body: AgeSettingsBody):
    """Set entry age/date and maximum-entry settings for a domain."""
    valid = {"none", "days_previous", "calendar_period"}
    if body.mode not in valid:
        raise HTTPException(status_code=400, detail=f"mode must be one of: {', '.join(valid)}")
    try:
        set_domain_age_settings(
            domain, body.mode,
            days=body.days,
            start_date=body.start_date or None,
            end_date=body.end_date or None,
            max_entries_enabled=body.max_entries_enabled,
            max_entries=body.max_entries,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    update_domain_age_settings_spec(
        domain,
        body.mode,
        days=body.days,
        start_date=body.start_date or None,
        end_date=body.end_date or None,
        max_entries_enabled=body.max_entries_enabled,
        max_entries=body.max_entries,
    )
    if body.max_entries_enabled and body.max_entries:
        delete_entries_over_limit(domain, body.max_entries)
    return {"ok": True}


@app.get("/api/domains/{domain}/feed-counts", tags=["domains"])
def api_feed_counts(domain: str):
    """Return per-feed entry counts for a domain."""
    return get_feed_counts(domain)


@app.post("/api/domains/{domain}/entries/purge-outside-calendar", tags=["content"])
def api_purge_outside_calendar(domain: str, start_date: str, end_date: str):
    """Delete all entries published outside the given date range."""
    delete_entries_outside_calendar(domain, start_date, end_date)
    return {"ok": True}


def korefeed_search(q: str, domain: Optional[str] = None, limit: int = 50) -> list[dict]:
    results, _failed_domains = search_entries_detailed(
        domain=domain or None,
        query=q,
        limit=limit,
        include_body=False,
    )
    return results


register_skill_invocation_routes(
    app,
    {
        "korefeed_search": korefeed_search,
        "korefeed_entries_list": api_get_entries,
    },
)


# UI routes live in app/endpoint_ui.py.
