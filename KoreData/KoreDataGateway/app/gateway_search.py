# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# gateway search module. This file groups related implementation behind a focused module boundary;
# callers use its types and functions instead of duplicating its local policy or mechanics.
# MARK: FUNCTIONS
# Function inventory:
# - build_artifact_ref: Builds artifact ref for this module.
# - parse_artifact_ref: Parses artifact ref for this module.
# - _map_feed_entry: Implements the  map feed entry operation for this module.
# - _map_reference_article: Implements the  map reference article operation for this module.
# - _map_rag_chunk: Implements the  map rag chunk operation for this module.
# - _parse_search_timestamp: Implements the  parse search timestamp operation for this module.
# - _merge_search_results: Implements the  merge search results operation for this module.
# - run_search: Runs search for this module.
# - _feeds: Implements the  feeds operation for this module.
# - _reference: Implements the  reference operation for this module.
# - _library: Implements the  library operation for this module.
# - _rag: Implements the  rag operation for this module.
# - _scrape: Implements the  scrape operation for this module.
# - _graph: Implements the  graph operation for this module.
# ====================================================================================================

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, unquote

from app.gateway_graph import search_graph
from app.gateway_library import search_library
from app.gateway_scrape import search_scrape


DEFAULT_SEARCH_DOMAINS = ("feeds", "reference", "library", "rag", "scrape")
SEARCH_DOMAINS         = (*DEFAULT_SEARCH_DOMAINS, "graph")


def build_artifact_ref(kind: str, **parts: Any) -> str:
    ref_parts = [kind]
    for key, value in parts.items():
        encoded = quote("" if value is None else str(value), safe="")
        ref_parts.append(f"{key}={encoded}")
    return "|".join(ref_parts)


def parse_artifact_ref(refid: str) -> tuple[str, dict[str, str]]:
    text = str(refid or "").strip()
    if not text:
        raise ValueError("Artifact ref is empty.")
    segments = text.split("|")
    kind     = segments[0].strip()
    if not kind:
        raise ValueError("Artifact ref is missing its kind.")
    values: dict[str, str] = {}
    for segment in segments[1:]:
        if "=" not in segment:
            raise ValueError(f"Malformed artifact ref component: {segment!r}")
        key, encoded = segment.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError("Artifact ref contains an empty key.")
        values[key] = unquote(encoded)
    return kind, values


def _map_feed_entry(entry: dict, cfg: dict[str, Any]) -> dict:
    domain = entry.get("domain", "")
    entry_id = entry.get("id", "")
    body = entry.get("page_text") or entry.get("content") or entry.get("body") or entry.get("summary") or ""
    return {
        "domain":       "feeds",
        "type":         "feed_entry",
        "artifact_ref": build_artifact_ref("feed_entry", domain=domain, id=entry_id),
        "id":           entry_id,
        "title":        entry.get("headline") or entry.get("title", ""),
        "source":       entry.get("feed_name") or entry.get("source_name") or domain,
        "published_at": entry.get("published") or entry.get("published_at"),
        "snippet":      body[:300].strip(),
        "url":          f"{cfg['korefeed_url']}/ui/feeds/{domain}/{entry_id}",
        "score":        entry.get("score"),
    }


def _map_reference_article(article: dict, cfg: dict[str, Any]) -> dict:
    title = article.get("title", "")
    return {
        "domain":       "reference",
        "type":         "reference_article",
        "artifact_ref": build_artifact_ref("reference_article", title=title),
        "title":        title,
        "summary":      article.get("summary", ""),
        "snippet":      article.get("snippet") or (article.get("summary") or "")[:300],
        "word_count":   article.get("word_count"),
        "url":          f"{cfg['korereference_url']}/ui/reference/{quote(title, safe='')}",
        "score":        article.get("score"),
    }


def _map_rag_chunk(chunk: dict, cfg: dict[str, Any]) -> dict:
    db_id = chunk.get("db", "default")
    return {
        "domain":       "rag",
        "type":         "rag_chunk",
        "artifact_ref": build_artifact_ref("rag_chunk", id=chunk.get("id"), db=db_id),
        "id":           chunk.get("id"),
        "title":        chunk.get("title", ""),
        "source":       chunk.get("source", ""),
        "tags":         chunk.get("tags", ""),
        "snippet":      chunk.get("snippet") or "",
        "url":          f"{cfg['korerag_url']}/ui/rag/{chunk.get('id', '')}?db={quote(str(db_id), safe='')}",
        "score":        chunk.get("score"),
    }


def _parse_search_timestamp(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def terms(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold())) - {"and", "or", "not"}


def _identity(row):
    # One book may match at several different passage offsets.
    if row.get("artifact_ref"):
        return row["artifact_ref"], row.get("offset_chars", 0)
    if row.get("domain") == "graph":
        return row.get("start"), row.get("connection"), row.get("end")
    return row.get("domain"), row.get("id") or row.get("url") or row.get("title")


def source_key(row):
    return str(row.get("source") or row.get("author") or row.get("route_id") or row.get("domain") or "").casefold()


def _duplicate(left, right):
    a, _, title, text = left
    b, _, other_title, other_text = right
    if a.get("domain") == "graph" or b.get("domain") == "graph":
        return False
    if a.get("url") and a["url"] == b.get("url") and a.get("offset_chars") == b.get("offset_chars"):
        return True
    overlap = len(text & other_text)
    similar = ((len(title) >= 4 and title == other_title and overlap >= 5)
               or (overlap >= 12 and overlap >= 0.82 * len(text | other_text)))
    if not similar:
        return False

    # Preserve differences in figures and negation even in otherwise syndicated text.
    def facts(row):
        content = f"{row.get('title', '')} {row.get('snippet', '')}"
        return set(re.findall(r"\b(?:\d+(?:\.\d+)?|not|never|no)\b", content.casefold()))

    return facts(a) == facts(b)


def fuse_results(batches, limit, intent="balanced", *, deduplicate=True):
    """Weighted reciprocal rank fusion. Each query/domain list contributes at most one vote per hit."""
    now = datetime.now(timezone.utc)
    candidates = {}
    for query, by_domain in batches:
        wanted = terms(query)
        for domain, rows in by_domain.items():
            seen = set()
            for rank, row in enumerate(rows, 1):
                key = _identity(row)
                if key in seen:
                    continue
                seen.add(key)
                title = terms(str(row.get("title") or ""))
                text  = terms(" ".join(str(row.get(field) or "") for field in ("snippet", "start", "end", "connection")))
                match = (len(wanted & title) + len(wanted & (title | text))) / max(1, 2 * len(wanted))
                weight = 0.55 + match
                if intent == "recent":
                    stamp = _parse_search_timestamp(row.get("published_at") or row.get("captured_at"))
                    if stamp and stamp <= now:
                        weight *= 1 + 2 / (1 + (now - stamp).days)
                elif intent == "background":
                    # Prefer traceable passages for background, without assuming any publisher is trustworthy.
                    if row.get("citation") or row.get("author"):
                        weight *= 1.5
                    elif domain in {"library", "reference"}:
                        weight *= 1.2
                if key not in candidates:
                    candidates[key] = [dict(row, domain=domain), 0.0, title, text]
                candidates[key][1] += weight / (60 + rank)

    # Re-score only the best remaining hit per source. Repeated sources and domains have diminishing returns.
    groups = {}
    for item in sorted(candidates.values(), key=lambda c: c[1]):
        row = item[0]
        groups.setdefault((row["domain"], source_key(row)), []).append(item)
    chosen, sources, domains = [], {}, {}
    def priority(group):
        domain, source = group
        return groups[group][-1][1] / (1 + 0.32 * domains.get(domain, 0) + 0.22 * sources.get(source, 0))

    while groups and len(chosen) < limit:
        group = max(groups, key=priority)
        item = groups[group].pop()
        if not groups[group]:
            del groups[group]
        row, score, title, text = item
        if deduplicate and any(_duplicate(item, other) for other in chosen):
            continue
        chosen.append(item)
        domain, source = group
        domains[domain] = domains.get(domain, 0) + 1
        sources[source] = sources.get(source, 0) + 1
    return [row for row, _, _, _ in chosen]


def _merge_search_results(results_by_domain: dict[str, list[dict]], query: str, limit: int) -> list[dict]:
    # A single collection already has a native ranking. Preserve counts for saved searches.
    if len(results_by_domain) == 1:
        return next(iter(results_by_domain.values()))[:limit]
    return fuse_results([(query, results_by_domain)], limit)


async def run_search(
    req,
    *,
    cfg: dict[str, Any],
    feed_client,
    lib_client,
    ref_client,
    rag_client,
    scrape_client,
    graph_client,
) -> dict:
    requested_domains = [domain.lower() for domain in req.domains] if req.domains else DEFAULT_SEARCH_DOMAINS
    limit             = req.limit

    async def _feeds():
        params: dict[str, Any] = {"q": req.query, "limit": limit, "full": "true"}
        if req.since:
            params["since"] = req.since
        if req.until:
            params["until"] = req.until
        response = await feed_client.get("/api/search", params=params, timeout=10.0)
        if response.status_code != 200:
            return {"status": "error", "results": [], "error": f"HTTP {response.status_code}", "warnings": []}
        payload = response.json() or []
        if not isinstance(payload, list):
            return {"status": "error", "results": [], "error": "Feed search returned a non-list payload.", "warnings": []}
        failed_domains = [part.strip() for part in str(response.headers.get("X-Kore-Failed-Domains", "")).split(",") if part.strip()]
        warnings: list[str] = []
        if failed_domains:
            warnings.append(f"Feed search skipped failing domains: {', '.join(failed_domains)}")
        return {"status": "partial" if failed_domains else "ok", "results": [_map_feed_entry(entry, cfg) for entry in payload[:limit]], "error": "", "warnings": warnings}

    async def _reference():
        params = {"q": req.query, "limit": limit}
        response = await ref_client.get("/api/search", params=params, timeout=10.0)
        if response.status_code != 200:
            return {"status": "error", "results": [], "error": f"HTTP {response.status_code}", "warnings": []}
        payload = response.json() or []
        if not isinstance(payload, list):
            return {"status": "error", "results": [], "error": "Reference search returned a non-list payload.", "warnings": []}
        return {"status": "ok", "results": [_map_reference_article(article, cfg) for article in payload[:limit]], "error": "", "warnings": []}

    async def _library():
        return await search_library(
            lib_client,
            query              = req.query,
            limit              = limit,
            cfg                = cfg,
            build_artifact_ref = build_artifact_ref,
        )

    async def _rag():
        params: dict[str, Any] = {"q": req.query, "limit": limit}
        response = await rag_client.get("/api/search/all", params=params, timeout=10.0)
        if response.status_code != 200:
            return {"status": "error", "results": [], "error": f"HTTP {response.status_code}", "warnings": []}
        payload = response.json() or []
        if not isinstance(payload, list):
            return {"status": "error", "results": [], "error": "RAG search returned a non-list payload.", "warnings": []}
        return {"status": "ok", "results": [_map_rag_chunk(chunk, cfg) for chunk in payload[:limit]], "error": "", "warnings": []}

    async def _scrape():
        return await search_scrape(
            scrape_client,
            query              = req.query,
            limit              = limit,
            cfg                = cfg,
            build_artifact_ref = build_artifact_ref,
        )

    async def _graph():
        return await search_graph(
            graph_client,
            query = req.query,
            limit = limit,
        )

    tasks: list[tuple[str, Any]] = []
    if "feeds" in requested_domains:
        tasks.append(("feeds", _feeds()))
    if "reference" in requested_domains:
        tasks.append(("reference", _reference()))
    if "library" in requested_domains:
        tasks.append(("library", _library()))
    if "rag" in requested_domains:
        tasks.append(("rag", _rag()))
    if "scrape" in requested_domains:
        tasks.append(("scrape", _scrape()))
    if "graph" in requested_domains:
        tasks.append(("graph", _graph()))

    gathered          = await asyncio.gather(*(coro for _, coro in tasks), return_exceptions=True)
    results_by_domain: dict[str, list[dict]] = {}
    domain_statuses:  dict[str, dict[str, Any]] = {}
    warnings:         list[str] = []

    for (key, _task), value in zip(tasks, gathered):
        if isinstance(value, Exception):
            results_by_domain[key] = []
            domain_statuses[key]   = {"status": "error", "count": 0, "error": str(value), "warnings": []}
            warnings.append(f"{key} search failed: {value}")
            continue

        payload          = value if isinstance(value, dict) else {}
        results          = payload.get("results") if isinstance(payload.get("results"), list) else []
        status           = str(payload.get("status") or "ok")
        error            = str(payload.get("error") or "")
        domain_warnings  = [str(item) for item in (payload.get("warnings") or []) if str(item).strip()]

        results_by_domain[key] = results
        domain_statuses[key]   = {
            "status":   status,
            "count":    len(results),
            "error":    error,
            "warnings": domain_warnings,
        }
        warnings.extend(domain_warnings)
        if error:
            warnings.append(f"{key} search failed: {error}")

    non_ok_statuses = [item.get("status") for item in domain_statuses.values() if item.get("status") != "ok"]
    total_results   = sum(len(items) for items in results_by_domain.values())
    if any(status == "error" for status in non_ok_statuses) and total_results == 0:
        overall_status = "error"
    elif non_ok_statuses:
        overall_status = "partial"
    else:
        overall_status = "ok"

    return {
        "query":                    req.query,
        "domains_searched":         [key for key, _ in tasks],
        "status":                   overall_status,
        "partial_failure":          overall_status != "ok",
        "result_counts_by_domain":  {key: len(value) for key, value in results_by_domain.items()},
        "domain_statuses":          domain_statuses,
        "warnings":                 warnings,
        "results":                  _merge_search_results(results_by_domain, req.query, limit),
        "results_by_domain":        results_by_domain,
    }
