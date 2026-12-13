# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Background RSS/Atom feed polling scheduler for KoreFeed.
#
# Runs a threading-based scheduler that polls each enabled feed on a configurable interval.
# Uses feedparser + trafilatura for article parsing.  Enforces age-based retention rules
# and logs polling activity to the KoreComms activity_log.
#
# Public API:
#   start()   -- launch the background polling thread (called from server.py lifespan)
#   stop()    -- signal the polling thread to exit
#
# Related modules:
#   - app/feed_manager.py  -- loads feed configuration (URLs, domains, enabled state)
#   - app/database.py      -- writes parsed articles to SQLite
#   - app/config.py        -- cfg (poll_interval, retention_days)
# MARK: FUNCTIONS
# Primary types: _AnchorParser.
# Function inventory:
# - _log_init: Implements the  log init operation for this module.
# - _trim_log_file_locked: Implements the  trim log file locked operation for this module.
# - _log: Implements the  log operation for this module.
# - _utc_now: Implements the  utc now operation for this module.
# - _utc_now_iso: Implements the  utc now iso operation for this module.
# - _touch_runtime: Implements the  touch runtime operation for this module.
# - _set_runtime: Implements the  set runtime operation for this module.
# - _age_seconds: Implements the  age seconds operation for this module.
# - _normalise_feed_text: Implements the  normalise feed text operation for this module.
# - _rss_entry_summary: Returns the public summary supplied by an RSS entry.
# - _fetch_page_text: Implements the  fetch page text operation for this module.
# - __init__: Implements the   init   operation for this module.
# - hrefs: Implements the hrefs operation for this module.
# - handle_starttag: Handles starttag for this module.
# - handle_endtag: Handles endtag for this module.
# - _extract_links: Implements the  extract links operation for this module.
# - _parse_json_items: Implements the  parse json items operation for this module.
# - _parse_date_flexible: Implements the  parse date flexible operation for this module.
# - _try_json_listing: Implements the  try json listing operation for this module.
# - _assess_html: Implements the  assess html operation for this module.
# - ingest_web_feed: Implements the ingest web feed operation for this module.
# - _try_save: Implements the  try save operation for this module.
# - ingest_json_listing_feed: Implements the ingest json listing feed operation for this module.
# - ingest_feed: Implements the ingest feed operation for this module.
# - _enqueue: Implements the  enqueue operation for this module.
# - _enqueue_due_feeds: Implements the  enqueue due feeds operation for this module.
# - _feed_is_current: Implements the  feed is current operation for this module.
# - _worker: Implements the  worker operation for this module.
# - _scheduler_keepalive: Implements the  scheduler keepalive operation for this module.
# - _feed_job_id: Implements the  feed job id operation for this module.
# - _watchdog: Implements the  watchdog operation for this module.
# - schedule_feeds: Implements the schedule feeds operation for this module.
# - trigger_immediate: Implements the trigger immediate operation for this module.
# - _daily_prune: Implements the  daily prune operation for this module.
# - start_scheduler: Starts scheduler for this module.
# - stop_scheduler: Stops scheduler for this module.
# - get_runtime_status: Returns runtime status for this module.
# ====================================================================================================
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
from html.parser import HTMLParser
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
)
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

class _AnchorParser(HTMLParser):
    """
    Collects <a href> links with semantic zone awareness.

    Priority order:
      1. Links inside <main> or <article> elements (content zone).
      2. Fallback: links outside <nav>, <header>, and <footer> (body links).

    Links inside navigation/header/footer are always excluded so that listing
    pages (e.g. news indexes) don't flood the crawl queue with site-chrome URLs.
    """

    def __init__(self):
        super().__init__()
        self._main_hrefs: list[str] = []  # links inside <main> / <article>
        self._body_hrefs: list[str] = []  # links outside nav/header/footer
        self._main_depth: int = 0         # nesting depth inside content zones
        self._skip_depth: int = 0         # nesting depth inside chrome zones

    @property
    def hrefs(self) -> list[str]:
        """Return content-zone links when available, else body-level fallback."""
        return self._main_hrefs if self._main_hrefs else self._body_hrefs

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("main", "article"):
            self._main_depth += 1
        elif tag in ("nav", "header", "footer"):
            self._skip_depth += 1
        elif tag == "a" and self._skip_depth == 0:
            for name, val in attrs:
                if name == "href" and val:
                    if self._main_depth > 0:
                        self._main_hrefs.append(val)
                    else:
                        self._body_hrefs.append(val)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("main", "article"):
            self._main_depth = max(0, self._main_depth - 1)
        elif tag in ("nav", "header", "footer"):
            self._skip_depth = max(0, self._skip_depth - 1)


def _extract_links(html: str, base_url: str) -> list[str]:
    """Return same-domain absolute hrefs from an HTML page, deduped, no fragments."""
    p = _AnchorParser()
    try:
        p.feed(html)
    except Exception:
        pass
    base_netloc = urlparse(base_url).netloc
    seen: set[str] = {base_url}
    result: list[str] = []
    for href in p.hrefs:
        try:
            abs_url = urljoin(base_url, href)
            parsed = urlparse(abs_url)
        except Exception:
            continue
        if parsed.scheme not in ("http", "https"):
            continue
        if parsed.netloc != base_netloc:
            continue
        clean = parsed._replace(fragment="").geturl()
        if clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


_MIN_ARTICLE_WORDS = 200  # word-count floor for calling a page an article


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


def _try_json_listing(page_url: str) -> tuple[str, list[tuple[str, str, str]]]:
    """Try a JSON listing API corresponding to a JS-rendered page URL.

    Strategy: inject ``/api`` before the URL path so that, for example,
    ``/news/?page=1&pageSize=25`` becomes ``/api/news?page=1&pageSize=25``.

    Returns ``(api_url, items)`` on success, or ``("", [])`` if not found.
    """
    try:
        parsed = urlparse(page_url)
        path = parsed.path.rstrip("/") or "/"
        api_url = parsed._replace(path=f"/api{path}").geturl()
        r = httpx.get(
            api_url, timeout=10, follow_redirects=True,
            headers={**_HTTP_HEADERS, "Accept": "application/json"},
        )
        if r.status_code != 200:
            return "", []
        ct = r.headers.get("content-type", "")
        if "json" not in ct and r.text.lstrip()[:1] not in ("{", "["):
            return "", []
        return api_url, _parse_json_items(r.json(), page_url)
    except Exception:
        return "", []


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
    result = extract_article(html, url)
    text = result.get("text") or ""
    title = _html.unescape(result.get("title") or "")
    # Fallback title extraction from <h1> or <title> tag
    if not title:
        m = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.IGNORECASE | re.DOTALL)
        if m:
            title = _html.unescape(re.sub(r'<[^>]+>', '', m.group(1)).strip())
    if not title:
        m = re.search(r'<title[^>]*>(.*?)</title>', html, re.IGNORECASE | re.DOTALL)
        if m:
            raw = _html.unescape(m.group(1).strip())
            title = re.split(r'\s[\-|\u2013]\s', raw)[0].strip()
    word_count = len(text.split())
    raw_date = result.get("date") or ""
    try:
        published = (
            datetime.strptime(raw_date[:10], "%Y-%m-%d").strftime("%Y-%m-%d 00:00:00")
            if raw_date else datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        )
    except ValueError:
        published = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    metadata = {
        "extraction_method": result["extraction_method"],
        "author": result.get("author") or "",
        "tags": list(result.get("categories") or []) + list(result.get("tags") or []),
        "summary": text[:300] if text else "",
        "word_count": word_count,
    }
    if word_count >= _MIN_ARTICLE_WORDS:
        return True, title, text, published, metadata
    return _assess_deagel_html(html, url) or (False, title, text, published, metadata)


def _content_stats(scores: list[float], summaries: int, duplicates: int) -> tuple[str, dict]:
    total = len(scores)
    average = round(sum(scores) / total, 3) if total else 0
    status = "none" if not total else "good" if average >= .5 else "summary" if summaries else "poor"
    return status, {"assessed": total, "empty": scores.count(0), "summaries": summaries,
                    "duplicates": duplicates, "average_quality": average}


def ingest_web_feed(feed: dict) -> None:
    t_start = datetime.utcnow()
    _log(f"Web crawl: {feed['name']} ({feed['url']})")

    # Fetch the starting page
    try:
        r0 = httpx.get(feed["url"], timeout=15, follow_redirects=True, headers=_HTTP_HEADERS)
        r0.raise_for_status()
        html0, base_url = r0.text, str(r0.url)
    except httpx.TimeoutException:
        duration = (datetime.utcnow() - t_start).total_seconds()
        update_feed_status(feed["id"], "error", error="Start page timed out (>15s)",
                           duration_s=duration, new_entries=0, content_status="none")
        return
    except Exception as exc:
        duration = (datetime.utcnow() - t_start).total_seconds()
        update_feed_status(feed["id"], "error", error=f"{type(exc).__name__}: {exc}",
                           duration_s=duration, new_entries=0, content_status="none")
        return

    visited: set[str] = {base_url}
    scores = []
    new_entries = pages_assessed = pages_with_content = 0

    def _try_save(url: str, html: str) -> bool:
        nonlocal pages_assessed, pages_with_content, new_entries
        pages_assessed += 1
        is_art, title, text, published, meta = _assess_html(html, url)
        scores.append(article_quality(text, title, published, meta.get("extraction_method", "site"))["quality"] if is_art else 0)
        if is_art:
            pages_with_content += 1
            if _feed_is_current(feed) and insert_entry(
                domain=feed["domain"], feed_name=feed["name"],
                headline=title or url, url=url,
                published=published, metadata=meta, page_text=text,
            ):
                new_entries += 1
        return is_art

    l1_links = _extract_links(html0, base_url)[:50]
    _log(f"  {feed['name']}: {len(l1_links)} level-1 candidates")

    # If the HTML has fewer than 5 content-zone links the page is likely JS-rendered
    # (a real listing page would have many article links; 1-4 are just inline references).
    # Auto-probe for a JSON listing API (inserts /api before the path).
    if len(l1_links) < 5:
        api_url, json_items = _try_json_listing(base_url)
        if json_items:
            _log(f"  {feed['name']}: JS-rendered page \u2014 delegating to JSON API fallback ({len(json_items)} candidates)")
            ingest_json_listing_feed({**feed, "url": api_url})
            return
        else:
            _log(f"  {feed['name']}: no links found; page may require JS rendering")

    l2_budget = 30  # total extra requests allowed for level-2 expansion

    for url1 in l1_links:
        if url1 in visited:
            continue
        visited.add(url1)
        try:
            r1 = httpx.get(url1, timeout=12, follow_redirects=True, headers=_HTTP_HEADERS)
            r1.raise_for_status()
            html1, final1 = r1.text, str(r1.url)
        except httpx.HTTPError as exc:
            scores.append(0)
            _log(f"Article request failed: {url1}: {exc}")
            continue
        is_art = _try_save(final1, html1)
        if not is_art and l2_budget > 0:
            for url2 in _extract_links(html1, final1)[:10]:
                if l2_budget <= 0:
                    break
                if url2 in visited:
                    continue
                visited.add(url2)
                l2_budget -= 1
                try:
                    r2 = httpx.get(url2, timeout=12, follow_redirects=True, headers=_HTTP_HEADERS)
                    r2.raise_for_status()
                    _try_save(str(r2.url), r2.text)
                except httpx.HTTPError as exc:
                    scores.append(0)
                    _log(f"Article request failed: {url2}: {exc}")
                    continue

    content_status, stats = _content_stats(scores, 0, pages_with_content - new_entries)
    duration = (datetime.utcnow() - t_start).total_seconds()
    update_feed_last_fetched(feed["id"])
    update_feed_status(feed["id"], "ok", error=None, duration_s=duration,
                       new_entries=new_entries, content_status=content_status, diagnostics=stats)
    _log(f"  {feed['name']}: +{new_entries} articles from {pages_assessed} pages in {duration:.1f}s [{content_status}]")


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

    age = get_domain_age_settings(feed["domain"])
    now = datetime.utcnow()
    gate_after: datetime | None = None
    gate_before: datetime | None = None
    if age["mode"] == "days_previous" and age["days"]:
        gate_after = now - timedelta(days=age["days"])
    elif age["mode"] == "calendar_period":
        if age["start_date"]:
            gate_after = datetime.strptime(age["start_date"], "%Y-%m-%d")
        if age["end_date"]:
            gate_before = datetime.strptime(age["end_date"], "%Y-%m-%d").replace(
                hour=23, minute=59, second=59
            )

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
