"""Poll RSS, website and JSON feeds on a shared background worker."""
import collections
import html as _html
import queue
import re
import threading
import feedparser
import httpx
import trafilatura
from KoreCommon.article_text import article_quality, best_text, embedded_text, extract_article
from datetime import datetime, timedelta
from itertools import islice
from bs4 import BeautifulSoup
from pathlib import Path
from urllib.parse import urljoin, urlparse

from apscheduler.schedulers.background import BackgroundScheduler

from app.config import cfg
from app.database import (
    apply_age_rule,
    delete_entries_over_limit,
    get_domain_age_settings,
    insert_entry,
    list_domains,
    recent_web_articles,
)
from app.web_articles import article_info, discover, publication_time, site_url, story_url
from app.feed_manager import get_domain_enabled, load_feeds, get_feed, update_feed_last_fetched, update_feed_status

scheduler = BackgroundScheduler(
    daemon=True,
    job_defaults={"misfire_grace_time": None, "coalesce": True},
)

_queue: queue.Queue = queue.Queue()
_state_lock = threading.Lock()
_queued_feed_ids: set[str] = set()
_current_feed_id: str | None = None
_worker_thread: threading.Thread | None = None
_watchdog_thread: threading.Thread | None = None
_watchdog_stop_event = threading.Event()

_runtime_lock = threading.Lock()
_runtime_state: dict[str, object] = {
    "worker_heartbeat_at":            None,
    "worker_loop_count":              0,
    "watchdog_heartbeat_at":          None,
    "watchdog_loop_count":            0,
    "scheduler_heartbeat_at":         None,
    "scheduler_heartbeat_count":      0,
    "last_due_scan_at":               None,
    "last_due_scan_reason":           "",
    "last_due_scan_enqueued":         0,
}

_HTTP_HEADERS = {
    "User-Agent": "MiniFeed/1.0 RSS Ingest Bot (+https://github.com/minifeed)"
}

_LOG_FILE = Path(cfg["data_dir"]) / "actions.log"
_LOG_MAX_LINES = 1000
_LOG_TRIM_MARGIN = 50
_log_lock = threading.Lock()
_log_buffer: collections.deque = collections.deque(maxlen=_LOG_MAX_LINES)
_log_line_count = 0
_WATCHDOG_INTERVAL_SECONDS = 20
_SCHEDULER_KEEPALIVE_SECONDS = 2
_WATCHDOG_ACTIVE_INTERVAL_SECONDS = 2
_FEED_JOB_PREFIX = "feed:"


def _log_init() -> None:
    """Seed the in-memory log buffer from the existing log file (if any)."""
    global _log_line_count
    _LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    if _LOG_FILE.exists():
        try:
            lines = _LOG_FILE.read_text(encoding="utf-8").splitlines(keepends=True)
            _log_buffer.extend(lines)
            _log_line_count = len(lines)
        except OSError:
            pass


_log_init()


def _trim_log_file_locked() -> None:
    global _log_line_count
    kept_lines = list(_log_buffer)
    _LOG_FILE.write_text("".join(kept_lines), encoding="utf-8")
    _log_line_count = len(kept_lines)


def _log(msg: str) -> None:
    """Append a timestamped line to actions.log and trim only when the cap is exceeded."""
    global _log_line_count
    line = f"[{datetime.now().isoformat(timespec='seconds')}] {msg}\n"
    with _log_lock:
        _log_buffer.append(line)
        with _LOG_FILE.open("a", encoding="utf-8") as handle:
            handle.write(line)
        _log_line_count += 1
        if _log_line_count > (_LOG_MAX_LINES + _LOG_TRIM_MARGIN):
            _trim_log_file_locked()


def _utc_now() -> datetime:
    return datetime.utcnow()


def _utc_now_iso() -> str:
    return _utc_now().isoformat(timespec="seconds")


def _touch_runtime(timestamp_key: str, counter_key: str | None = None) -> None:
    with _runtime_lock:
        _runtime_state[timestamp_key] = _utc_now_iso()
        if counter_key is not None:
            _runtime_state[counter_key] = int(_runtime_state.get(counter_key) or 0) + 1


def _set_runtime(**updates: object) -> None:
    with _runtime_lock:
        _runtime_state.update(updates)


def _age_seconds(iso_text: object) -> float | None:
    if not iso_text:
        return None
    try:
        then = datetime.fromisoformat(str(iso_text))
    except Exception:
        return None
    return max(0.0, (_utc_now() - then).total_seconds())


def _normalise_feed_text(value: str) -> str:
    text = _html.unescape(str(value or ""))
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _embedded_body(entry: dict) -> str:
    return max((
        embedded_text(str(item.get("value") or ""))
        for item in entry.get("content") or [] if isinstance(item, dict)
        and item.get("type", "text/plain") in ("text/html", "text/plain", "application/xhtml+xml")
    ), key=len, default="")


def _rss_entry_summary(entry: dict) -> str:
    """Return an RSS entry's public summary, including Atom content fallbacks."""
    def clean(value: object) -> str:
        return _normalise_feed_text(re.sub(r"<[^>]+>", " ", str(value or "")))

    summary = clean(entry.get("summary", ""))
    if summary:
        return summary
    return _embedded_body(entry)


def _fetch_page_text(url: str) -> tuple[str, str]:
    try:
        resp = httpx.get(url, timeout=20, follow_redirects=True, headers=_HTTP_HEADERS)
        resp.raise_for_status()
        article = extract_article(resp.text, str(resp.url))
        return article["extraction_method"], article["text"]
    except (httpx.HTTPError, ValueError) as exc:
        _log(f"Article retrieval failed for {url}: {exc}")
        return "failed", ""


# ---------------------------------------------------------------------------
# Web-crawl feed helpers
# ---------------------------------------------------------------------------

_WEB_STORY_LIMIT   = 20
_WEB_PAGE_LIMIT    = 30
_WEB_SECTION_LIMIT = 3
_MIN_ARTICLE_WORDS = 200


# ---------------------------------------------------------------------------
# JSON listing helpers  (for JS-rendered news indexes)
# ---------------------------------------------------------------------------

def _parse_json_items(data: object, page_url: str) -> list[tuple[str, str, str]]:
    """Extract (absolute_url, title, date_str) tuples from a JSON API response.

    Handles a top-level list, or a dict with items at common key paths one or
    two levels deep (e.g. ``results.items``, ``data``, ``articles`` …).
    """
    origin = f"{urlparse(page_url).scheme}://{urlparse(page_url).netloc}"

    # Locate the items list
    items: list | None = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("items", "data", "results", "articles", "posts", "news", "entries", "content"):
            val = data.get(key)
            if isinstance(val, list):
                items = val
                break
            if isinstance(val, dict):
                for sub in ("items", "data", "results", "articles", "posts", "entries"):
                    if isinstance(val.get(sub), list):
                        items = val[sub]
                        break
            if items is not None:
                break
    if not items:
        return []

    result: list[tuple[str, str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        # URL
        url_val: str | None = None
        for f in ("url", "link", "href", "slug", "permalink"):
            v = item.get(f)
            if v and isinstance(v, str):
                url_val = v
                break
        if not url_val:
            continue
        abs_url = (
            urljoin(origin + "/", url_val.lstrip("/"))
            if url_val.startswith("/")
            else url_val
        )
        if not abs_url.startswith(("http://", "https://")):
            continue
        # Title
        title = ""
        for f in ("title", "name", "headline", "subject", "heading"):
            v = item.get(f)
            if v and isinstance(v, str):
                title = _html.unescape(v).replace("\xa0", " ").strip()
                break
        # Date
        date_str = ""
        for f in ("date", "published", "publishedAt", "published_at",
                  "created_at", "createdAt", "pubDate", "datePublished"):
            v = item.get(f)
            if v and isinstance(v, str):
                date_str = v
                break
        result.append((abs_url, title, date_str))
    return result


_DATE_FORMATS = [
    "%m/%d/%Y %I:%M:%S %p",   # 4/15/2026 12:00:00 AM  (DE&S style)
    "%m/%d/%Y %H:%M:%S",
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d %B %Y",
    "%B %d, %Y",
]


def _parse_date_flexible(date_str: str) -> str:
    """Parse a date string in various common formats; returns YYYY-MM-DD HH:MM:SS."""
    s = date_str.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").strftime("%Y-%m-%d 00:00:00")
    except ValueError:
        pass
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _try_json_listing(client: httpx.Client, page_url: str) -> list[tuple[str, str, str]]:
    """Try a JSON listing API corresponding to a JS-rendered page URL.

    Strategy: inject ``/api`` before the URL path so that, for example,
    ``/news/?page=1&pageSize=25`` becomes ``/api/news?page=1&pageSize=25``.

    """
    try:
        parsed = urlparse(page_url)
        path = parsed.path.rstrip("/") or "/"
        api_url = parsed._replace(path=f"/api{path}").geturl()
        response = _web_page(client, api_url)
        return _parse_json_items(response.json(), page_url)
    except (httpx.HTTPError, ValueError):
        return []


def _assess_deagel_html(html: str, url: str) -> tuple[bool, str, str, str, dict] | None:
    """Extract a Deagel release from its client-rendered page shell.

    Deagel supplies the release in the initial document, but its Blazor markup
    prevents generic extractors from associating the body with an article.
    Keep this deliberately site-specific so a generic page with a short
    Trafilatura result cannot be promoted accidentally.
    """
    host = urlparse(url).hostname or ""
    if host.lower() not in {"deagel.com", "www.deagel.com"}:
        return None

    text = re.sub(
        r"<script\b[^>]*>.*?</script>|<style\b[^>]*>.*?</style>",
        " ",
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = _html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"\s+", " ", text).strip()
    match = re.search(
        r"\bReleased on (?P<date>[A-Za-z]+, [A-Za-z]+ \d{1,2}, \d{4})\s+"
        r"(?P<body>.*?)(?=\s+(?:Source:\s+https?://|Resources\b)|$)",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None

    title = text[:match.start()].rsplit("Confirm", 1)[-1].strip()
    title_words = title.split()
    half         = len(title_words) // 2
    if len(title_words) % 2 == 0 and title_words[:half] == title_words[half:]:
        title = " ".join(title_words[:half])

    body       = match.group("body").strip()
    word_count = len(body.split())
    if not title or word_count < 40:
        return None
    try:
        published = datetime.strptime(
            match.group("date"),
            "%A, %B %d, %Y",
        ).strftime("%Y-%m-%d 00:00:00")
    except ValueError:
        published = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    return True, title, body, published, {
        "author":     "",
        "tags":       [],
        "summary":    body[:300],
        "word_count": word_count,
    }


def _assess_html(html: str, url: str) -> tuple[bool, str, str, str, dict]:
    """Return whether *html* is an article and the content suitable for storage."""
    soup = BeautifulSoup(html, "html.parser")
    info = article_info(soup, url)
    if info is None:
        return False, "", "", "", {}
    result     = extract_article(soup, url)
    text       = result.get("text") or ""
    title      = _html.unescape(info["title"] or result.get("title") or "")
    word_count = len(text.split())
    published  = publication_time(info["date"], result.get("date"))
    metadata = {
        "canonical_url":     info["canonical"],
        "extraction_method": result["extraction_method"],
        "author":            result.get("author") or "",
        "tags":              list(result.get("categories") or []) + list(result.get("tags") or []),
        "summary":           text[:300],
        "word_count":        word_count,
    }
    dedicated = result["extraction_method"] in {"article_body", "json_ld"}
    supported = dedicated or info["prose"] >= 80
    minimum   = 100 if info["marked"] and title else _MIN_ARTICLE_WORDS
    if supported and word_count >= minimum and (title or dedicated):
        return True, title, text, published, metadata
    return _assess_deagel_html(html, url) or (False, title, text, published, metadata)


def _content_stats(scores: list[float], summaries: int, duplicates: int) -> tuple[str, dict]:
    total = len(scores)
    average = round(sum(scores) / total, 3) if total else 0
    status = "none" if not total else "good" if average >= .5 else "summary" if summaries else "poor"
    return status, {"assessed": total, "empty": scores.count(0), "summaries": summaries,
                    "duplicates": duplicates, "average_quality": average}


def _age_window(domain: str) -> tuple[datetime | None, datetime | None]:
    age = get_domain_age_settings(domain)
    gate_after = gate_before = None
    if age["mode"] == "days_previous" and age["days"]:
        gate_after = _utc_now() - timedelta(days=age["days"])
    elif age["mode"] == "calendar_period":
        if age["start_date"]:
            gate_after = datetime.fromisoformat(age["start_date"])
        if age["end_date"]:
            gate_before = datetime.fromisoformat(age["end_date"]).replace(hour=23, minute=59, second=59)
    return gate_after, gate_before


def _web_page(client: httpx.Client, url: str) -> httpx.Response:
    """Keep discovered links on the publisher's site, including redirects."""
    for _ in range(5):
        response = client.get(url)
        if not response.has_redirect_location:
            response.raise_for_status()
            return response
        target = site_url(str(response.url), response.headers["location"])
        if not target or target == url:
            raise ValueError("Off-site or circular redirect")
        url = target
    raise ValueError("Too many redirects")


def _web_candidates(client: httpx.Client, html: str, base: str) -> dict[str, tuple[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    links, sections = discover(soup, base)
    if not links:
        # A JavaScript shell can still advertise a server-rendered feed.
        for tag in soup.select('link[rel="alternate"][type][href]'):
            if tag["type"] not in ("application/rss+xml", "application/atom+xml"):
                continue
            url = site_url(base, tag["href"])
            if not url or "comment" in url.lower():
                continue
            try:
                entries = feedparser.parse(_web_page(client, url).content).entries
                links = [link for entry in entries
                         if entry.get("link") and (link := story_url(base, entry["link"])) and link != base]
            except (httpx.HTTPError, ValueError) as exc:
                _log(f"Advertised feed failed: {url}: {exc}")
            break
    if len(links) < 5:
        for section in sections[:_WEB_SECTION_LIMIT]:
            try:
                response = _web_page(client, section)
                more, _  = discover(BeautifulSoup(response.text, "html.parser"), str(response.url))
                links.extend(more)
            except (httpx.HTTPError, ValueError) as exc:
                _log(f"Section request failed: {section}: {exc}")
    if links:
        return dict.fromkeys(islice(dict.fromkeys(links), _WEB_PAGE_LIMIT), ("", ""))
    items = _try_json_listing(client, base)
    return {link: (title, date) for url, title, date in items[:_WEB_PAGE_LIMIT]
            if (link := story_url(base, url))}


def ingest_web_feed(feed: dict) -> None:
    started = _utc_now()
    domain  = feed["domain"]
    scores  = []
    seen    = set()
    bodies  = set()
    saved = accepted = reused = rejected = expired = failed = 0
    _log(f"Web crawl: {feed['name']} ({feed['url']})")
    after, before = _age_window(domain)
    with httpx.Client(timeout=12, headers={"User-Agent": "KoreFeed/1.0"}) as client:
        try:
            root = client.get(feed["url"], timeout=15, follow_redirects=True)
            root.raise_for_status()
            base  = str(root.url)
            links = _web_candidates(client, root.text, base)
        except (httpx.HTTPError, ValueError) as exc:
            update_feed_status(feed["id"], "error", error=str(exc), new_entries=0,
                               duration_s=(_utc_now() - started).total_seconds(), content_status="none")
            return

        cached = recent_web_articles(domain, list(links))
        seen.add(site_url(base, base))
        for url, (listing_title, listing_date) in links.items():
            if accepted >= _WEB_STORY_LIMIT:
                break
            if url in seen:
                continue
            if url in cached:
                published, quality = cached[url]
                date = datetime.fromisoformat(published)
                if (after and date < after) or (before and date > before):
                    expired += 1
                    continue
                seen.add(url)
                scores.append(quality)
                reused   += 1
                accepted += 1
                continue
            try:
                response = _web_page(client, url)
                final    = story_url(base, str(response.url))
                if not final or final in seen:
                    continue
                if "html" not in response.headers.get("content-type", "text/html").lower():
                    rejected += 1
                    continue
                ok, title, text, published, meta = _assess_html(response.text, final)
            except (httpx.HTTPError, ValueError, RecursionError) as exc:
                scores.append(0)
                failed += 1
                _log(f"Article request failed: {url}: {exc}")
                continue
            if not ok:
                rejected += 1
                continue
            canonical = meta.get("canonical_url", final)
            if canonical in seen or text in bodies:
                continue
            seen.update((url, final, canonical))
            bodies.add(text)
            title = title or listing_title
            if listing_date:
                published = _parse_date_flexible(listing_date)
            date = datetime.fromisoformat(published)
            if (after and date < after) or (before and date > before):
                expired += 1
                continue
            if not _feed_is_current(feed):
                return
            accepted += 1
            scores.append(article_quality(text, title, published, meta.get("extraction_method", "site"))["quality"])
            if insert_entry(domain=domain, feed_name=feed["name"], headline=title or canonical, url=canonical,
                            published=published, metadata=meta, page_text=text):
                saved += 1

    status, stats = _content_stats(scores, 0, accepted - saved)
    stats.update(candidates=len(links), rejected=rejected, outside_window=expired, reused=reused, failed=failed)
    duration = (_utc_now() - started).total_seconds()
    update_feed_last_fetched(feed["id"])
    update_feed_status(feed["id"], "ok", duration_s=duration, new_entries=saved,
                       content_status=status, diagnostics=stats)
    _log(f"  {feed['name']}: +{saved} stories, {reused} cached, {rejected} rejected, "
         f"{expired} outside date window, {failed} failed in {duration:.1f}s")


def ingest_json_listing_feed(feed: dict) -> None:
    """Ingest a feed whose URL is a paginated JSON listing API.

    Fetches the API URL, extracts article URLs from the JSON response,
    then fetches and extracts full text for each article page.
    The JSON title and date are used as fallbacks when trafilatura cannot
    extract them from the article page.
    """
    t_start = datetime.utcnow()
    _log(f"JSON listing: {feed['name']} ({feed['url']})")

    try:
        r0 = httpx.get(
            feed["url"], timeout=15, follow_redirects=True,
            headers={**_HTTP_HEADERS, "Accept": "application/json"},
        )
        r0.raise_for_status()
        data = r0.json()
        base_url = str(r0.url)
    except Exception as exc:
        duration = (datetime.utcnow() - t_start).total_seconds()
        update_feed_status(feed["id"], "error", error=f"{type(exc).__name__}: {exc}",
                           duration_s=duration, new_entries=0, content_status="none")
        return

    candidates = _parse_json_items(data, base_url)
    _log(f"  {feed['name']}: {len(candidates)} article candidates")
    if not candidates:
        duration = (datetime.utcnow() - t_start).total_seconds()
        update_feed_status(feed["id"], "error", error="No article URLs found in JSON response",
                           duration_s=duration, new_entries=0, content_status="none")
        return

    visited: set[str] = set()
    new_entries = pages_assessed = pages_with_content = 0

    scores = []
    for abs_url, json_title, json_date in candidates:
        if abs_url in visited:
            continue
        visited.add(abs_url)
        pages_assessed += 1
        try:
            r = httpx.get(abs_url, timeout=15, follow_redirects=True, headers=_HTTP_HEADERS)
            r.raise_for_status()
            html = r.text
        except httpx.HTTPError as exc:
            _log(f"Article request failed: {abs_url}: {exc}")
            scores.append(0)
            continue
        _is_art, title, text, published, meta = _assess_html(html, abs_url)
        # Supplement missing title / date from the JSON listing.
        # JSON API dates are always preferred — trafilatura rarely finds them
        # on JS-rendered sites and defaults to utcnow() which is unreliable.
        if not title and json_title:
            title = json_title
        if json_date:
            published = _parse_date_flexible(json_date)
        scores.append(article_quality(text, title, published, meta.get("extraction_method", "site"))["quality"])
        if text:
            pages_with_content += 1
            if _feed_is_current(feed) and insert_entry(
                domain=feed["domain"], feed_name=feed["name"],
                headline=title or abs_url, url=abs_url,
                published=published, metadata=meta, page_text=text,
            ):
                new_entries += 1

    content_status, stats = _content_stats(scores, 0, pages_with_content - new_entries)
    duration = (datetime.utcnow() - t_start).total_seconds()
    update_feed_last_fetched(feed["id"])
    update_feed_status(feed["id"], "ok", error=None, duration_s=duration,
                       new_entries=new_entries, content_status=content_status, diagnostics=stats)
    _log(f"  {feed['name']}: +{new_entries} articles from {pages_assessed} pages in {duration:.1f}s [{content_status}]")


def ingest_feed(feed: dict) -> None:
    if feed.get("type") == "web":
        ingest_web_feed(feed)
        _apply_entry_limit(feed["domain"])
        return
    if feed.get("type") == "json_listing":
        ingest_json_listing_feed(feed)
        _apply_entry_limit(feed["domain"])
        return
    _log(f"Ingesting: {feed['name']}")
    t_start = datetime.utcnow()

    gate_after, gate_before = _age_window(feed["domain"])

    # Fetch the RSS feed via httpx so we can enforce a timeout
    try:
        rss_resp = httpx.get(
            feed["url"], timeout=15, follow_redirects=True, headers=_HTTP_HEADERS
        )
        rss_resp.raise_for_status()
    except httpx.TimeoutException:
        duration = (datetime.utcnow() - t_start).total_seconds()
        msg = "feed fetch timed out (>15s)"
        _log(f"  {feed['name']}: {msg}")
        update_feed_status(feed["id"], "error", error=msg, duration_s=duration, new_entries=0,
                           content_status="none")
        return
    except Exception as exc:
        duration = (datetime.utcnow() - t_start).total_seconds()
        msg = f"{type(exc).__name__}: {exc}"
        _log(f"  {feed['name']}: {msg}")
        update_feed_status(feed["id"], "error", error=msg, duration_s=duration, new_entries=0,
                           content_status="none")
        return

    try:
        parsed = feedparser.parse(rss_resp.text)
        new_entries = 0
        entries_processed = 0
        scores = []
        summaries_with_content = 0
        for entry in parsed.entries:
            headline = _normalise_feed_text(entry.get("title", ""))
            url      = str(entry.get("link", "") or "").strip()
            summary  = _rss_entry_summary(entry)
            pub_parsed = entry.get("published_parsed") or entry.get("updated_parsed")
            if pub_parsed:
                pub_dt = datetime(*pub_parsed[:6])
                published = pub_dt.strftime("%Y-%m-%d %H:%M:%S")
                if gate_after and pub_dt < gate_after:
                    continue
                if gate_before and pub_dt > gate_before:
                    continue
            else:
                published = entry.get("published", entry.get("updated", ""))
            entries_processed += 1
            metadata = {
                "author":  _normalise_feed_text(entry.get("author", "")),
                "tags":    [_normalise_feed_text(t.get("term", "")) for t in entry.get("tags", [])],
                "summary": summary,
            }
            page = _fetch_page_text(url) if url else ("missing_url", "")
            embedded = _embedded_body(entry)
            candidates = [page, ("summary", summary)]
            if embedded:
                candidates.insert(0, ("embedded", embedded))
            method, page_text = best_text(candidates, headline)
            metadata["extraction_method"] = method
            scores.append(article_quality(page_text, headline, published, method)["quality"])
            if page_text and method == "summary":
                summaries_with_content += 1
            inserted = _feed_is_current(feed) and insert_entry(
                domain=feed["domain"],
                feed_name=feed["name"],
                headline=headline,
                url=url,
                published=published,
                metadata=metadata,
                page_text=page_text,
            )
            if inserted:
                new_entries += 1
    except Exception as exc:
        duration = (datetime.utcnow() - t_start).total_seconds()
        msg = f"{type(exc).__name__}: {exc}"
        _log(f"  Error ingesting {feed['name']}: {msg}")
        update_feed_status(feed["id"], "error", error=msg, duration_s=duration, new_entries=0)
        return

    content_status, stats = _content_stats(scores, summaries_with_content, entries_processed - new_entries)

    duration = (datetime.utcnow() - t_start).total_seconds()
    update_feed_last_fetched(feed["id"])
    update_feed_status(feed["id"], "ok", error=None, duration_s=duration, new_entries=new_entries,
                       content_status=content_status, diagnostics=stats)
    _apply_entry_limit(feed["domain"])
    _log(f"  {feed['name']}: +{new_entries} entries in {duration:.1f}s [{content_status}]")


def _apply_entry_limit(domain: str) -> None:
    settings = get_domain_age_settings(domain)
    if settings["max_entries_enabled"] and settings["max_entries"]:
        delete_entries_over_limit(domain, settings["max_entries"])


def _enqueue(feed: dict, *, quiet_skip: bool = False) -> bool:
    """Called by the scheduler; skips queuing if the feed was fetched recently."""
    # Reload from disk so we see the updated last_fetched_at
    current = get_feed(feed["id"])
    if current is None:
        return False  # feed was deleted
    if not current.get("domain_enabled", True):
        if not quiet_skip:
            _log(f"  Skipping {current['name']} - domain {current.get('domain', '?')} disabled")
        return False
    last = current.get("last_fetched_at")
    if last:
        try:
            last_dt = datetime.fromisoformat(last)
            next_due = last_dt + timedelta(minutes=current["update_rate"])
            now = datetime.utcnow()
            if now < next_due:
                mins = int((next_due - now).total_seconds() / 60)
                if not quiet_skip:
                    _log(f"  Skipping {current['name']} — next fetch in ~{mins}m")
                return False
        except ValueError:
            pass  # malformed timestamp, fetch anyway

    fid = str(current.get("id", ""))
    if not fid:
        return False
    with _state_lock:
        if fid == _current_feed_id or fid in _queued_feed_ids:
            if not quiet_skip:
                _log(f"  Skipping {current['name']} - already queued/running")
            return False
        _queued_feed_ids.add(fid)
    _queue.put(current)
    return True


def _enqueue_due_feeds(reason: str = "watchdog", max_count: int | None = None) -> int:
    """Queue due feeds, optionally limiting how many are advanced in one pass."""
    enqueued = 0
    for feed in load_feeds():
        if not feed.get("domain_enabled", True):
            continue
        if _enqueue(feed, quiet_skip=True):
            enqueued += 1
            if max_count is not None and enqueued >= max_count:
                break
    _set_runtime(
        last_due_scan_at       = _utc_now_iso(),
        last_due_scan_reason   = reason,
        last_due_scan_enqueued = enqueued,
    )
    return enqueued


def _feed_is_current(feed: dict) -> bool:
    """Return whether a queued feed still exists in the same domain."""
    feed_id = str(feed.get("id") or "")
    current = get_feed(feed_id) if feed_id else None
    return current is not None and current.get("domain") == feed.get("domain")


def _worker() -> None:
    """Single background thread: drains the queue one feed at a time."""
    global _current_feed_id
    while True:
        _touch_runtime("worker_heartbeat_at", "worker_loop_count")
        try:
            feed = _queue.get(timeout=5)
        except queue.Empty:
            continue
        fid = str(feed.get("id", ""))
        if fid:
            with _state_lock:
                _queued_feed_ids.discard(fid)
                _current_feed_id = fid
        try:
            # Queue items are snapshots. A feed may have been edited or removed
            # after it was queued, so resolve it again immediately before work.
            current = get_feed(fid) if fid else None
            if current is None:
                _log(f"  Skipping removed feed {feed.get('name', fid or '?')}")
            else:
                ingest_feed(current)
        except Exception as exc:
            # A transient filesystem failure (for example a Dropbox lock on a
            # feed-state file) must not kill the sole ingest worker.
            _log(f"  Unexpected failure for {feed.get('name', fid or '?')}: {type(exc).__name__}: {exc}")
        finally:
            if fid:
                with _state_lock:
                    if _current_feed_id == fid:
                        _current_feed_id = None
            _queue.task_done()


def _scheduler_keepalive() -> None:
    _touch_runtime("scheduler_heartbeat_at", "scheduler_heartbeat_count")


def _feed_job_id(feed_id: object) -> str:
    return f"{_FEED_JOB_PREFIX}{feed_id}"


def _watchdog() -> None:
    """Independent due-scan loop so feed updates are never tied to UI presence."""
    global _worker_thread
    while True:
        _touch_runtime("watchdog_heartbeat_at", "watchdog_loop_count")
        if _worker_thread is None or not _worker_thread.is_alive():
            _log("Watchdog: worker thread not alive - restarting it")
            _worker_thread = threading.Thread(target=_worker, daemon=True, name="ingest-worker")
            _worker_thread.start()
        enqueued = _enqueue_due_feeds(reason="watchdog", max_count=1)
        if enqueued:
            _log(f"Watchdog: queued {enqueued} due feed(s)")
        else:
            _log("Watchdog: nothing to process")
        wait_seconds = _WATCHDOG_ACTIVE_INTERVAL_SECONDS if enqueued else _WATCHDOG_INTERVAL_SECONDS
        if _watchdog_stop_event.wait(wait_seconds):
            break


def schedule_feeds() -> None:
    """Rebuild the scheduler job list from the current feed inventory."""
    for job in list(scheduler.get_jobs()):
        if str(job.id).startswith(_FEED_JOB_PREFIX):
            scheduler.remove_job(job.id)
    now = datetime.utcnow()
    for feed in load_feeds():
        if not feed.get("domain_enabled", True):
            continue
        # Align the first tick to last_fetched_at + update_rate so the scheduler
        # doesn't drift relative to actual fetch times after a restart.
        next_run = None
        last = feed.get("last_fetched_at")
        if last:
            try:
                next_run = datetime.fromisoformat(last) + timedelta(minutes=feed["update_rate"])
                if next_run < now:
                    next_run = now  # already overdue — fire immediately
            except Exception:
                pass
        scheduler.add_job(
            _enqueue,
            "interval",
            minutes=feed["update_rate"],
            args=[feed],
            id=_feed_job_id(feed["id"]),
            replace_existing=True,
            next_run_time=next_run,
        )


def trigger_immediate(feed: dict) -> None:
    """Push a feed directly onto the ingest queue."""
    if not feed.get("domain_enabled", True):
        _log(f"  Skipping manual trigger for {feed.get('name', '?')} - domain {feed.get('domain', '?')} disabled")
        return
    fid = str(feed.get("id", ""))
    if fid:
        with _state_lock:
            if fid == _current_feed_id or fid in _queued_feed_ids:
                _log(f"  Skipping manual trigger for {feed.get('name', '?')} - already queued/running")
                return
            _queued_feed_ids.add(fid)
    _queue.put(feed)


def _daily_prune() -> None:
    """Apply each domain's age rule once per day. Called hourly; skips if already done today."""
    for domain in list_domains():
        # A disabled domain is fully paused: no ingest work and no automatic age-rule culling.
        if not get_domain_enabled(domain):
            continue
        n = apply_age_rule(domain)
        if n:
            _log(f"Daily prune: {domain} - {n} entries removed")


def start_scheduler() -> None:
    global _worker_thread, _watchdog_thread
    _watchdog_stop_event.clear()
    _touch_runtime("worker_heartbeat_at")
    _touch_runtime("watchdog_heartbeat_at")
    _touch_runtime("scheduler_heartbeat_at")

    # Start the single worker thread.
    _worker_thread = threading.Thread(target=_worker, daemon=True, name="ingest-worker")
    _worker_thread.start()

    # Start an independent watchdog loop so due-feed scans continue even if the UI
    # is absent and resume-from-sleep does not rely on APScheduler alone.
    _watchdog_thread = threading.Thread(target=_watchdog, daemon=True, name="ingest-watchdog")
    _watchdog_thread.start()

    # Run startup pruning in the background so uvicorn can respond immediately.
    threading.Thread(target=_daily_prune, daemon=True, name="startup-prune").start()

    schedule_feeds()

    # Hourly job: applies age rules for any domain not yet pruned today
    scheduler.add_job(
        _daily_prune,
        "interval",
        hours=1,
        id="daily_prune",
        replace_existing=True,
    )

    scheduler.add_job(
        _scheduler_keepalive,
        "interval",
        seconds=_SCHEDULER_KEEPALIVE_SECONDS,
        id="scheduler_keepalive",
        replace_existing=True,
    )

    # Enqueue feeds that are due — respects last_fetched_at gate
    _enqueue_due_feeds(reason="startup")

    scheduler.start()


def stop_scheduler() -> None:
    _watchdog_stop_event.set()
    if scheduler.running:
        scheduler.shutdown(wait=False)
    if _watchdog_thread is not None and _watchdog_thread.is_alive():
        _watchdog_thread.join(timeout=2)


def get_runtime_status() -> dict:
    with _runtime_lock:
        runtime = dict(_runtime_state)
    with _state_lock:
        current_feed_id   = _current_feed_id
        queued_feed_count = len(_queued_feed_ids)

    runtime["queue_depth"]                       = _queue.qsize()
    runtime["queued_feed_count"]                 = queued_feed_count
    runtime["current_feed_id"]                   = current_feed_id
    runtime["worker_thread_alive"]               = bool(_worker_thread and _worker_thread.is_alive())
    runtime["watchdog_thread_alive"]             = bool(_watchdog_thread and _watchdog_thread.is_alive())
    runtime["scheduler_running"]                 = bool(scheduler.running)
    runtime["worker_heartbeat_stale_seconds"]    = _age_seconds(runtime.get("worker_heartbeat_at"))
    runtime["watchdog_heartbeat_stale_seconds"]  = _age_seconds(runtime.get("watchdog_heartbeat_at"))
    runtime["scheduler_heartbeat_stale_seconds"] = _age_seconds(runtime.get("scheduler_heartbeat_at"))
    runtime["watchdog_phase"]                    = int(runtime.get("watchdog_loop_count") or 0) % 2
    return runtime
