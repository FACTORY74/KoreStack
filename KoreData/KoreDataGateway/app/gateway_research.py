"""Bounded, read-only research over the installed KoreData services."""
import asyncio
import re
from datetime import datetime, time, timedelta, timezone
from itertools import combinations

import httpx

from app.gateway_api import SearchRequest
from app.gateway_search import DEFAULT_SEARCH_DOMAINS, SEARCH_DOMAINS, _parse_search_timestamp, fuse_results, parse_artifact_ref, source_key, terms


_PAGE_FURNITURE = re.compile(
    r"(?im)^[ \t]*(?:advertisement|listen(?: to this article)?|\w+ narration|share this article|"
    r"subscribe (?:now|to .*)|discover more from .*|to report an error,.*|(?:home|menu)(?:\s*\|.*)?)[ \t]*$"
)


def passage(text, queries, offset=0, width=900, *, article=False):
    """Select a contiguous extract. Offsets refer to the original source, before any formatting."""
    wanted = [terms(q) for q in queries]
    best = None
    for start in range(0, min(len(text), 500_000), width // 2):
        if start:
            # Prefer a nearby sentence or word boundary, keeping offsets into the unmodified text.
            boundary = re.search(r"(?<=[.!?])\s+|\n+", text[start:start + 100])
            if not boundary:
                boundary = re.search(r"\s+", text[start:start + 50])
            if boundary:
                start += boundary.end()
        block = text[start:start + width]
        words = terms(_PAGE_FURNITURE.sub("", block) if article else block)
        matches = [len(words & q) / max(1, len(q)) for q in wanted]
        score = max(matches) + 0.15 * sum(matches)
        if not score or (best and score <= best[0]):
            continue
        best = (score, dict(text=block, offset_chars=offset + start, length_chars=len(block),
                            matches=[i for i, value in enumerate(matches) if value >= 2 / 3]))
    return best[1] if best else None


def possible_conflicts(rows):
    """Flag closely matching statements for inspection, never resolve a disagreement by vote."""
    statements = []
    for i, row in enumerate(rows):
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", row["passage"]["text"]):
            numbers = set(re.findall(r"\b\d+(?:\.\d+)?%?", sentence))
            words = terms(re.sub(r"\d+", "", sentence))
            polarity = bool(re.search(r"\b(?:not|never|no)\b", sentence, re.I))
            if len(words) >= 5:
                statements.append((i, words, numbers, polarity))
    flags = {}
    for (a, left, x, neg), (b, right, y, other_neg) in combinations(statements, 2):
        if a == b or len(left & right) < 0.8 * len(left | right):
            continue
        if neg != other_neg or (x and y and x != y):
            flags[a, b] = "negation" if neg != other_neg else "numbers"
    return [{"results": [a + 1, b + 1], "check": reason} for (a, b), reason in flags.items()]


async def research(queries, *, search, read, read_book, domains=None, intent="balanced",
                   limit=4, expansion_budget=1, since=None, until=None, hours=None):
    if not isinstance(queries, list) or not 1 <= len(queries) <= 4 or not all(
            isinstance(q, str) and 0 < len(q.strip()) <= 240 for q in queries):
        raise ValueError("Supply 1–4 non-empty queries of at most 240 characters each.")
    if domains is not None and (not isinstance(domains, list) or any(d not in SEARCH_DOMAINS for d in domains)):
        raise ValueError(f"Choose domains from {SEARCH_DOMAINS}")
    if intent not in ("balanced", "recent", "background"):
        raise ValueError("Choose balanced, recent or background.")
    if type(limit) is not int or not 1 <= limit <= 5 or type(expansion_budget) is not int or not 0 <= expansion_budget <= 2:
        raise ValueError("Use 1–5 source reads and 0–2 follow-up searches.")
    queries = list(dict.fromkeys(q.strip() for q in queries))
    if not all(terms(q) for q in queries):
        raise ValueError("Each query must include searchable words.")
    dated = any(value is not None for value in (since, until, hours))
    start = end = None
    if dated:
        if domains and domains != ["feeds"]:
            raise ValueError("Publication windows require feeds only.")
        domains = ["feeds"]
        now = datetime.now(timezone.utc)
        if hours is not None:
            if type(hours) is not int or not 1 <= hours <= 8760 or since or until:
                raise ValueError("Specify either hours (1-8760) or calendar bounds.")
            start = now - timedelta(hours=hours)
        elif since is not None:
            start = _parse_search_timestamp(since)
            if not start:
                raise ValueError("Invalid since date")
        end = _parse_search_timestamp(until) if until is not None else now
        if not end:
            raise ValueError("Invalid until date")
        if until and len(until) == 10:
            end = datetime.combine(end.date(), time.max, timezone.utc)
        end = min(now, end)
        if start and start > end:
            raise ValueError("The publication window is empty or reversed.")

    scopes = list(dict.fromkeys(domains or DEFAULT_SEARCH_DOMAINS))
    text_domains = [d for d in scopes if d != "graph"]
    if not text_domains:
        raise ValueError("Include a text domain to verify leads. Use koredata_search for graph-only results.")

    warnings, searches, batches, leads = [], [], [], []
    deadline = asyncio.get_running_loop().time() + 25

    async def bounded(awaitable, seconds):
        remaining = deadline - asyncio.get_running_loop().time()
        return await asyncio.wait_for(awaitable, timeout=max(0, min(seconds, remaining)))

    async def lookup(q, targets):
        try:
            req = SearchRequest(query=q, domains=targets, limit=50 if dated else 10,
                                since=start.date().isoformat() if start else None,
                                until=end.date().isoformat() if end else None)
            return await bounded(search(req), 10)
        except (TimeoutError, OSError, ValueError, httpx.HTTPError) as exc:
            return {"status": "error", "warnings": [type(exc).__name__]}

    def collect(q, payload, targets):
        results = payload.get("results_by_domain", {})
        if dated:
            results = {"feeds": [hit for hit in results.get("feeds", [])
                                 if (stamp := _parse_search_timestamp(hit.get("published_at")))
                                 and (not start or stamp >= start) and stamp <= end]}
        searches.append(dict(query=q, status=payload.get("status", "error"),
                             counts={d: len(results.get(d, [])) for d in targets}))
        warnings.extend(payload.get("warnings", []))
        batches.append((q, {d: results[d] for d in text_domains if d in results}))
        for edge in results.get("graph", []):
            for name in (edge.get("start"), edge.get("end")):
                if (name and terms(q) & (terms(edge.get("start") or "") | terms(edge.get("end") or ""))
                        and not terms(name) <= terms(q) and len(name) <= 100):
                    leads.append(name)

    # A graph lookup counts against the expansion budget unless explicitly requested.
    jobs = [(q, scopes) for q in queries]
    if not domains and expansion_budget == 2:
        jobs.append((queries[0], ["graph"]))
        expansion_budget -= 1
    responses = await asyncio.gather(*(lookup(q, ds) for q, ds in jobs))
    for (q, targets), payload in zip(jobs, responses):
        collect(q, payload, targets)

    initial = fuse_results(batches, 10, intent)
    # A matching title may supply an alternative name. Keep the original topic in the follow-up.
    for hit in initial:
        title = hit.get("title") or ""
        if 0 < len(title) <= 80 and terms(title) & terms(queries[0]):
            leads.append(title)
    alternatives = []
    for name in leads:
        if any(terms(name) == terms(q) for q in queries + alternatives):
            continue
        if len(alternatives) >= expansion_budget:
            break
        # Keep graph discovery anchored to the original request, even for ambiguous names.
        if not terms(name) & terms(queries[0]):
            name = queries[0] + " " + name
        if name not in alternatives and name not in queries:
            alternatives.append(name)
    for q, payload in zip(alternatives, await asyncio.gather(*(lookup(q, text_domains) for q in alternatives))):
        collect(q, payload, text_domains)

    ranked = fuse_results(batches, 40, intent)
    # Reserve a place for each question when it has a relevant candidate. Fusion can
    # otherwise allow one well-represented question to consume the entire read budget.
    available = [hit for hit in ranked if hit.get("artifact_ref")]
    candidates = []
    for query in queries[:limit]:
        wanted = terms(query)
        def overlap(hit):
            return len(wanted & terms(f"{hit.get('title', '')} {hit.get('snippet', '')}"))
        best = max(available, key=overlap, default=None)
        if best and overlap(best) and best not in candidates:
            candidates.append(best)
    candidates.extend(hit for hit in available if hit not in candidates)
    candidates = candidates[:limit]

    async def extract(hit):
        ref = hit["artifact_ref"]
        kind, parts = parse_artifact_ref(ref)
        if kind == "library_book":
            offset = max(0, int(hit.get("offset_chars") or 0) - 400)
            body = await bounded(read_book(parts["book_id"], offset, 16000), 8)
        else:
            body = await bounded(read(ref), 8)
        if body.get("error"):
            raise ValueError(body["error"])
        text = next((body[k] for k in ("page_text", "body", "chunk", "text", "content")
                     if isinstance(body.get(k), str) and body[k].strip()), "")
        if not text:
            raise ValueError("Source contains no readable text")
        snippet = await asyncio.to_thread(passage, text, queries, int(body.get("offset_chars") or 0), article=dated)
        if not snippet:
            return None
        row = {key: hit[key] for key in ("artifact_ref", "domain", "id", "title", "source", "author",
               "url", "published_at", "route_id", "book_url", "chapter_url", "passage_url", "citation") if hit.get(key)}
        if kind == "feed_entry" and body.get("url"):
            row["url"] = body["url"]
        row["passage"] = snippet
        return row

    reads = await asyncio.gather(*(extract(hit) for hit in candidates), return_exceptions=True)
    rows = []
    for hit, row in zip(candidates, reads):
        if isinstance(row, BaseException) or not row:
            reason = type(row).__name__ if row else "No matching passage in the scanned text"
            warnings.append(f"{hit['artifact_ref']}: {reason}")
        else:
            rows.append(row)
    covered = {i for row in rows for i in row["passage"]["matches"]}
    gaps = [q for i, q in enumerate(queries) if i not in covered]
    conflicts = possible_conflicts(rows)
    sources = {source_key(row) for row in rows}
    issues = []
    if gaps:
        issues.append("missing_query_coverage")
    if len(sources) < 2:
        issues.append("limited_source_diversity")
    if conflicts:
        issues.append("verify_conflicting_statements")
    if warnings or any(s["status"] != "ok" for s in searches):
        issues.append("incomplete_retrieval")
    status = "error" if all(s["status"] == "error" for s in searches) else "partial" if issues else "ok"
    return dict(status=status, searches=searches, warnings=warnings,
                time_window=dict(since_utc=start.isoformat() if start else None, until_utc=end.isoformat()) if dated else None,
                assessment=dict(issues=issues, uncovered=gaps, possible_conflicts=conflicts,
                                queries=len(queries), covered=len(covered), sources=len(sources),
                                reads=len(candidates), domains=sorted({row["domain"] for row in rows})), results=rows)
