# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# endpoint ui module. This file groups related implementation behind a focused module boundary;
# callers use its types and functions instead of duplicating its local policy or mechanics.
# MARK: FUNCTIONS
# Function inventory:
# - _add_next_mins: Implements the  add next mins operation for this module.
# - _normalise_entry_text: Implements the  normalise entry text operation for this module.
# - _normalise_entry_for_display: Implements the  normalise entry for display operation for this module.
# - register_feed_ui: Registers feed ui for this module.
# - route_root: Implements the route root operation for this module.
# - route_ui: Implements the route ui operation for this module.
# - web_index: Implements the web index operation for this module.
# - web_incoming_entries: Implements the web incoming entries operation for this module.
# - web_search: Implements the web search operation for this module.
# - web_domain: Implements the web domain operation for this module.
# - web_entry: Implements the web entry operation for this module.
# - web_update_entry_content: Implements the web update entry content operation for this module.
# - web_create_domain: Implements the web create domain operation for this module.
# - web_delete_domain: Implements the web delete domain operation for this module.
# - web_rename_domain: Implements the web rename domain operation for this module.
# - web_set_domain_enabled: Implements the web set domain enabled operation for this module.
# - web_add_feed: Implements the web add feed operation for this module.
# - web_delete_feed: Implements the web delete feed operation for this module.
# - web_update_feed: Implements the web update feed operation for this module.
# - web_refresh_feed: Implements the web refresh feed operation for this module.
# - web_delete_entry: Implements the web delete entry operation for this module.
# - web_delete_older_than: Implements the web delete older than operation for this module.
# - web_delete_by_feed: Implements the web delete by feed operation for this module.
# - web_bulk_delete_entries: Implements the web bulk delete entries operation for this module.
# - web_set_age_mode: Implements the web set domain limit operation for this module.
# - web_delete_outside_calendar: Implements the web delete outside calendar operation for this module.
# ====================================================================================================

import json
import html as _html
import os
import re
from datetime import datetime
from math import ceil
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, FileSystemLoader

from app.database import (
    delete_domain_db,
    delete_entries_by_ids,
    delete_entries_by_feed,
    delete_entries_older_than,
    delete_entries_outside_calendar,
    delete_entries_over_limit,
    delete_entry,
    get_domain_age_settings,
    get_entries,
    get_entry,
    get_entry_count,
    get_feed_counts,
    get_incoming_entries,
    init_db,
    list_domains,
    search_entries,
    set_domain_age_settings,
    update_entry_page_text,
)
from app.feed_manager import (
    SEQUENCE_MINUTES,
    add_feed,
    create_domain,
    delete_domain_feeds,
    get_feed,
    list_feed_domains,
    load_feeds,
    next_feed_due,
    remove_feed,
    rename_domain,
    sequence_feeds,
    set_domain_enabled,
    sync_domain_spec,
    update_domain_age_settings_spec,
    update_feed,
    validate_domain_name,
)
from app.ingest import get_runtime_status, schedule_feeds, trigger_immediate
from app.overview import get_feed_overview, invalidate_feed_overview


_FEED_UI_ROOT = Path(
    os.environ.get(
        "KORE_KOREFEED_UI_DIR",
        str(Path(__file__).resolve().parents[3] / "KoreUI" / "KoreData" / "KoreFeed"),
    )
).resolve()
TEMPLATES_DIR = Path(
    os.environ.get(
        "KORE_KOREFEED_TEMPLATES_DIR",
        str(_FEED_UI_ROOT / "templates"),
    )
).resolve()
_SHARED_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "KoreUI" / "KoreData" / "KoreDataGateway" / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.loader = ChoiceLoader([
    FileSystemLoader(str(TEMPLATES_DIR)),
    FileSystemLoader(str(_SHARED_TEMPLATES_DIR)),
])


def _add_next_mins(feeds: list[dict]) -> None:
    now = datetime.utcnow()
    for feed in feeds:
        due = next_feed_due(feed)
        secs = ceil((due - now).total_seconds()) if due else None
        feed["_next_secs"] = secs
        feed["_next_mins"] = ceil(secs / 60) if secs is not None else None


def _normalise_entry_text(value: object) -> str:
    text = _html.unescape(str(value or ""))
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _normalise_entry_for_display(entry: dict) -> dict:
    if entry.get("headline"):
        entry["headline"] = _normalise_entry_text(entry.get("headline"))
    metadata = entry.get("metadata")
    if isinstance(metadata, dict):
        if metadata.get("author"):
            metadata["author"] = _normalise_entry_text(metadata.get("author"))
        if metadata.get("summary"):
            metadata["summary"] = _normalise_entry_text(metadata.get("summary"))
        if isinstance(metadata.get("tags"), list):
            metadata["tags"] = [_normalise_entry_text(tag) for tag in metadata["tags"]]
    return entry


def _quality_summary(feed: dict) -> str:
    stats = feed.get("diagnostics")
    if feed.get("last_error"):
        return feed["last_error"]
    if not stats:
        return "Not assessed yet"
    if "candidates" in stats:
        if not stats["candidates"]:
            return "No story links found. Try a news section URL or the publisher's RSS feed."
        return (
            f"{feed['last_new_entries']} new, {stats['reused']} cached, {stats['rejected']} rejected, "
            f"{stats['outside_window']} outside date range, {stats['failed']} failed. "
            f"Quality {stats['average_quality']} / 1."
        )
    return (
        f"{stats['average_quality']} / 1, {stats['assessed']} assessed, {stats['empty']} without article, "
        f"{stats['summaries']} summaries, {stats['duplicates']} duplicates"
    )


def register_feed_ui(app: FastAPI) -> None:
    @app.get("/", include_in_schema=False)
    def route_root():
        return RedirectResponse("/ui/feeds")

    @app.get("/ui", include_in_schema=False)
    def route_ui():
        return RedirectResponse("/ui/feeds")

    @app.get("/ui/feeds", response_class=HTMLResponse, include_in_schema=False)
    def web_index(request: Request):
        overview     = get_feed_overview()
        domains      = overview["domains"]
        all_feeds    = overview["all_feeds"]
        _add_next_mins(all_feeds)
        all_feeds.sort(
            key = lambda feed: (
                feed["_next_secs"] is None,
                feed["_next_secs"] if feed["_next_secs"] is not None else 0,
                str(feed.get("last_fetched_at") or ""),
                str(feed.get("domain") or ""),
                str(feed.get("id") or feed.get("name") or ""),
            )
        )
        return templates.TemplateResponse(
            request,
            "feed_index.html",
            {
                "domains":      domains,
                "all_feeds":    all_feeds,
                "feed_runtime": get_runtime_status(),
            },
        )

    @app.get("/ui/feeds/search", response_class=HTMLResponse, include_in_schema=False)
    def web_search(
        request: Request,
        q:       str            = "",
        domain:  Optional[str]  = None,
        since:   Optional[str]  = None,
        until:   Optional[str]  = None,
        limit:   int            = 50,
    ):
        results     = []
        search_error = ""
        if q.strip():
            results = search_entries(domain or None, q, limit=limit, include_body=False, since=since, until=until)
            results = [_normalise_entry_for_display(result) for result in results]
        return templates.TemplateResponse(
            request,
            "feed_search.html",
            {
                "results": results,
                "q":       q,
                "domain":  domain,
                "since":   since or "",
                "until":   until or "",
                "limit":   limit,
                "search_error": search_error,
            },
        )

    @app.get("/ui/feeds/incoming", response_class=HTMLResponse, include_in_schema=False)
    def web_incoming_entries(request: Request, limit: int = 100, offset: int = 0):
        limit    = max(1, min(limit, 500))
        offset   = max(offset, 0)
        receipts = get_incoming_entries(limit=limit + 1, offset=offset)
        has_next = len(receipts) > limit
        if has_next:
            receipts = receipts[:limit]
        return templates.TemplateResponse(
            request,
            "feed_incoming.html",
            {
                "receipts":     receipts,
                "limit":        limit,
                "offset":       offset,
                "has_next":     has_next,
                "has_previous": offset > 0,
            },
        )

    @app.get("/ui/feeds/{domain}", response_class=HTMLResponse, include_in_schema=False)
    def web_domain(request: Request, domain: str, limit: int = 50, offset: int = 0, feed_name: str = ""):
        entries       = get_entries(domain, limit=limit, offset=offset, feed_name=feed_name)
        entries       = [_normalise_entry_for_display(entry) for entry in entries]
        all_domains   = [{"domain": item, "entry_count": get_entry_count(item)} for item in sorted(set(list_domains()) | set(list_feed_domains()))]
        all_feeds     = load_feeds()
        age_settings  = get_domain_age_settings(domain)
        feed_counts   = get_feed_counts(domain)
        domain_info   = next((item for item in all_domains if item["domain"] == domain), {})
        total         = feed_counts.get(feed_name, 0) if feed_name else domain_info.get("entry_count", len(entries))
        feeds         = [feed for feed in all_feeds if feed.get("domain") == domain]
        for feed in feeds:
            feed["quality_summary"] = _quality_summary(feed)
        configured_feed_names = {
            str(feed.get("name") or "").strip()
            for feed in feeds
            if str(feed.get("name") or "").strip()
        }
        sources = configured_feed_names.union(feed_counts)
        if feed_name:
            sources.add(feed_name)
        feed_delete_options = [
            {
                "name":       feed_name,
                "entry_count": entry_count,
                "is_active":  feed_name in configured_feed_names,
            }
            for feed_name, entry_count in sorted(feed_counts.items(), key=lambda item: item[0].casefold())
        ]
        _add_next_mins(feeds)
        feed_refresh_mins = {feed["id"]: feed.get("_next_mins") for feed in feeds}
        feed_refresh_secs = {feed["id"]: feed.get("_next_secs") for feed in feeds}
        return templates.TemplateResponse(
            request,
            "feed_domain.html",
            {
                "domain":            domain,
                "entries":           entries,
                "total":             total,
                "limit":             limit,
                "offset":            offset,
                "feeds":             feeds,
                "entry_sources":     sorted(sources, key=str.casefold),
                "selected_source":   feed_name,
                "feed_delete_options": feed_delete_options,
                "age_settings":      age_settings,
                "feed_counts":       feed_counts,
                "feed_refresh_mins": feed_refresh_mins,
                "sequence_minutes":  SEQUENCE_MINUTES,
                "feed_refresh_secs": feed_refresh_secs,
            },
        )

    @app.get("/ui/feeds/{domain}/{entry_id}", response_class=HTMLResponse, include_in_schema=False)
    def web_entry(request: Request, domain: str, entry_id: int):
        entry = get_entry(domain, entry_id)
        if not entry:
            raise HTTPException(status_code=404, detail="Entry not found")
        if entry.get("metadata") and isinstance(entry["metadata"], str):
            try:
                entry["metadata"] = json.loads(entry["metadata"])
            except Exception:
                pass
        entry = _normalise_entry_for_display(entry)
        return templates.TemplateResponse(request, "feed_entry.html", {"domain": domain, "entry": entry})

    @app.post("/ui/feeds/{domain}/{entry_id}/content", include_in_schema=False)
    def web_update_entry_content(domain: str, entry_id: int, page_text: str = Form(...)):
        update_entry_page_text(domain, entry_id, page_text)
        return RedirectResponse(f"/ui/feeds/{domain}/{entry_id}", status_code=303)

    @app.post("/ui/feeds/domains/create", include_in_schema=False)
    def web_create_domain(domain: str = Form(...)):
        try:
            domain = validate_domain_name(domain)
            created = create_domain(domain)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not created:
            raise HTTPException(status_code=409, detail="Domain already exists")
        init_db(domain)
        invalidate_feed_overview()
        return RedirectResponse("/ui/feeds", status_code=303)

    @app.post("/ui/feeds/domains/{domain}/delete", include_in_schema=False)
    def web_delete_domain(domain: str):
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
        return RedirectResponse("/ui/feeds", status_code=303)

    @app.post("/ui/feeds/domains/{domain}/rename", include_in_schema=False)
    def web_rename_domain(domain: str, new_name: str = Form(...)):
        try:
            renamed = rename_domain(domain, new_name)
        except (FileExistsError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not renamed:
            raise HTTPException(status_code=404, detail="Domain not found")
        invalidate_feed_overview()
        schedule_feeds()
        return RedirectResponse("/ui/feeds", status_code=303)

    @app.post("/ui/feeds/domains/{domain}/enabled", include_in_schema=False)
    def web_set_domain_enabled(domain: str, enabled: str = Form("true")):
        is_enabled = str(enabled).strip().lower() in {"1", "true", "yes", "on"}
        try:
            updated = set_domain_enabled(domain, is_enabled)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not updated:
            raise HTTPException(status_code=404, detail="Domain not found")
        invalidate_feed_overview()
        schedule_feeds()
        return JSONResponse({"domain": domain, "enabled": is_enabled})

    @app.post("/ui/feeds/{domain}/feeds/add", include_in_schema=False)
    def web_add_feed(
        domain:      str,
        name:        str = Form(...),
        url:         str = Form(...),
        update_rate: int = Form(60),
        feed_type:   str = Form("rss"),
    ):
        try:
            domain = validate_domain_name(domain)
            feed   = add_feed(domain, name, url, update_rate, feed_type=feed_type)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        init_db(domain)
        invalidate_feed_overview()
        schedule_feeds()
        trigger_immediate(feed)
        return RedirectResponse(f"/ui/feeds/{domain}", status_code=303)

    @app.post("/ui/feeds/{domain}/feeds/sequence", include_in_schema=False)
    def web_sequence_feeds(domain: str, minutes: int = Form(...)):
        try:
            delays = sequence_feeds(domain, minutes)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        invalidate_feed_overview()
        schedule_feeds(domain=domain)
        return JSONResponse({"next_minutes": delays})

    @app.post("/ui/feeds/{domain}/feeds/{feed_id}/delete", include_in_schema=False)
    def web_delete_feed(domain: str, feed_id: str):
        if not remove_feed(feed_id):
            raise HTTPException(status_code=404, detail="Feed not found")
        invalidate_feed_overview()
        schedule_feeds()
        return RedirectResponse(f"/ui/feeds/{domain}", status_code=303)

    @app.post("/ui/feeds/{domain}/feeds/{feed_id}/update", include_in_schema=False)
    def web_update_feed(
        domain:      str,
        feed_id:     str,
        name:        str = Form(...),
        url:         str = Form(...),
        update_rate: int = Form(60),
        feed_type:   str = Form("rss"),
    ):
        updated = update_feed(feed_id, name, url, update_rate, feed_type)
        if updated is None:
            raise HTTPException(status_code=404, detail="Feed not found")
        invalidate_feed_overview()
        schedule_feeds()
        return RedirectResponse(f"/ui/feeds/{domain}", status_code=303)

    @app.post("/ui/feeds/{domain}/feeds/{feed_id}/refresh", include_in_schema=False)
    def web_refresh_feed(domain: str, feed_id: str):
        feed = get_feed(feed_id)
        if not feed:
            raise HTTPException(status_code=404, detail="Feed not found")
        trigger_immediate(feed)
        return JSONResponse({"triggered": feed_id})

    @app.post("/ui/feeds/{domain}/entries/{entry_id}/delete", include_in_schema=False)
    def web_delete_entry(domain: str, entry_id: int):
        if not delete_entry(domain, entry_id):
            raise HTTPException(status_code=404, detail="Entry not found")
        return JSONResponse({"deleted": entry_id})

    @app.post("/ui/feeds/{domain}/entries/delete-older-than", include_in_schema=False)
    def web_delete_older_than(domain: str, days: float = Form(...)):
        delete_entries_older_than(domain, days)
        return RedirectResponse(f"/ui/feeds/{domain}", status_code=303)

    @app.post("/ui/feeds/{domain}/entries/delete-by-feed", include_in_schema=False)
    def web_delete_by_feed(domain: str, feed_name: str = Form(...)):
        delete_entries_by_feed(domain, feed_name)
        return RedirectResponse(f"/ui/feeds/{domain}", status_code=303)

    @app.post("/ui/feeds/entries/bulk-delete", include_in_schema=False)
    def web_bulk_delete_entries(request: Request, sel: list[str] = Form(default=[])):
        by_domain: dict[str, list[int]] = {}
        for item in sel:
            parts = item.split(":", 1)
            if len(parts) == 2:
                domain, entry_id = parts
                try:
                    by_domain.setdefault(domain, []).append(int(entry_id))
                except ValueError:
                    pass
        for domain, ids in by_domain.items():
            delete_entries_by_ids(domain, ids)
        ref = request.headers.get("referer", "/ui/feeds/search")
        return RedirectResponse(ref, status_code=303)

    @app.post("/ui/feeds/{domain}/settings/age-mode", include_in_schema=False)
    def web_set_age_mode(
        request:    Request,
        domain:     str,
        mode:       str            = Form(...),
        days:       Optional[int]  = Form(None),
        start_date: Optional[str]  = Form(None),
        end_date:   Optional[str]  = Form(None),
        max_entries_enabled: bool  = Form(False),
        max_entries: Optional[int] = Form(None),
    ):
        try:
            set_domain_age_settings(
                domain, mode, days=days, start_date=start_date, end_date=end_date,
                max_entries_enabled=max_entries_enabled, max_entries=max_entries,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        update_domain_age_settings_spec(
            domain, mode, days=days, start_date=start_date, end_date=end_date,
            max_entries_enabled=max_entries_enabled, max_entries=max_entries,
        )
        sync_domain_spec(domain)
        if max_entries_enabled and max_entries:
            delete_entries_over_limit(domain, max_entries)
        if "application/json" in request.headers.get("accept", ""):
            return {"ok": True}
        return RedirectResponse(f"/ui/feeds/{domain}", status_code=303)

    @app.post("/ui/feeds/{domain}/entries/delete-outside-calendar", include_in_schema=False)
    def web_delete_outside_calendar(
        domain:     str,
        start_date: str = Form(...),
        end_date:   str = Form(...),
    ):
        delete_entries_outside_calendar(domain, start_date, end_date)
        return RedirectResponse(f"/ui/feeds/{domain}", status_code=303)
