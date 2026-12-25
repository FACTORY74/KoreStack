"""Resumable Gutenberg collection builds. Only explicitly approved items enter a collection."""
import json
import re
import sqlite3
import threading
import zlib
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from time import time
from typing import Annotated
from urllib.parse import quote, unquote, urlencode, urlsplit
from uuid import uuid4

import httpx
from fastapi import Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app import database as db
from app.books import edition_key
from app.config import cfg
from app.quality import INDEX_TITLE, cached_assessment, compare, scan


class Options(BaseModel):
    catalog: str
    host: str
    zim: str = Field(pattern=r"^[\w.-]+$")
    author: str = ""
    language: str = Field(default="", pattern=r"^([a-zA-Z]{2,3})?$")
    title: str = ""
    limit: int = Field(default=100, ge=1, le=500)
    min_score: int = Field(default=70, ge=0, le=100)
    refresh: bool = False
    include_editions: bool = False
    preserve_translations: bool = False
    review_anthologies: bool = False


_lock = threading.RLock()
_active = {}
_steps = {"discovery", "analysis", "import"}


def _store():
    conn = sqlite3.connect(db.DATA_DIR / "builds.sqlite3", timeout=15)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, summary TEXT, detail TEXT);
        CREATE TABLE IF NOT EXISTS cache(url TEXT PRIMARY KEY, fetched REAL, data BLOB);
        CREATE TABLE IF NOT EXISTS staged(job TEXT, number INTEGER, payload BLOB, PRIMARY KEY(job,number));
    """)
    return conn


def _save(conn, job):
    summary = {k: job[k] for k in ("id", "created", "options", "phase")}
    with conn:
        conn.execute("INSERT OR REPLACE INTO jobs VALUES(?,?,?)",
                     (job["id"], json.dumps(summary), json.dumps(job)))


def _load(conn, key):
    row = conn.execute("SELECT detail FROM jobs WHERE id=?", (key,)).fetchone()
    if not row:
        raise HTTPException(404, "Build not found")
    return json.loads(row[0])


def _pack(data):
    return zlib.compress(json.dumps(data, ensure_ascii=False).encode())


def _unpack(data):
    return json.loads(zlib.decompress(data))


def _fetch(conn, client, url, refresh, *, index=False):
    if not refresh:
        row = conn.execute("SELECT data FROM cache WHERE url=? AND fetched>?", (url, time() - 86400)).fetchone()
        if row:
            return _unpack(row[0])
    response = client.get(url)
    response.raise_for_status()
    if index:
        match = re.fullmatch(r"\s*var\s+(?:authors_)?json_data\s*=\s*(\[.*\])\s*;?\s*", response.text, re.S)
        if not match:
            raise ValueError("Unsupported Gutenberg index: expected json_data array")
        result = json.loads(match[1])
    else:
        from app.endpoint_api import _parse_gutenberg_html

        mime = response.headers.get("content-type", "").split(";")[0].lower()
        if mime and mime not in ("text/html", "application/xhtml+xml"):
            raise ValueError(f"Expected HTML, received {mime}")
        result = _parse_gutenberg_html(response.text)
        if not result["body"]:
            raise ValueError("Empty book text")
    with conn:
        conn.execute("DELETE FROM cache WHERE fetched<=?", (time() - 86400,))
        conn.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?)", (url, time(), _pack(result)))
    return result


def _normal(text):
    return " ".join((text or "").casefold().split())


def source_defaults(catalog=""):
    """Only suggest a previously used source; discovery still requires a user action."""
    configured = (cfg.get("kiwix_url") or "").rstrip("/")
    for key in db._selected_catalog_ids(catalog=catalog or None):
        with db.db_connection(key) as conn:
            rows = conn.execute("""SELECT source_id FROM books WHERE source='kiwix'
                                   AND source_id LIKE '%gutenberg%' ORDER BY id DESC LIMIT 10""").fetchall()
        for row in rows:
            url = urlsplit(row[0])
            host = f"{url.scheme}://{url.netloc}"
            if url.scheme not in ("http", "https") or not url.hostname or url.username or (configured and host != configured):
                continue
            path = url.fragment if url.path.rstrip("/") == "/viewer" else url.path.removeprefix("/content/")
            zim = path.split("/")[0]
            if re.fullmatch(r"gutenberg[\w.-]*", zim):
                return host, zim
    if catalog:
        return source_defaults()
    return configured, ""


def stage_urls(urls, catalog):
    from app.endpoint_api import _fallback_title_from_url

    catalog = db._normalize_catalog_id(catalog)
    if catalog not in db.list_writable_catalogs():
        raise HTTPException(422, "Choose a writable collection.")
    items = []
    for raw in dict.fromkeys(url.strip() for url in urls):
        if not raw or raw.startswith("#"):
            continue
        url = urlsplit(raw)
        if url.scheme not in ("http", "https") or not url.hostname or url.username:
            raise HTTPException(422, "Only HTTP(S) book URLs are supported.")
        title = _fallback_title_from_url(raw)
        if url.path.rstrip("/") == "/viewer":
            zim, _, article = url.fragment.partition("/")
            if not zim or not article:
                raise HTTPException(422, "Expected a Kiwix viewer URL with an archive and article.")
            raw = f"{url.scheme}://{url.netloc}/content/{zim}/{article}"
            title = unquote(article.rsplit(".", 1)[0].replace("_", " "))
        items.append(dict(number=len(items) + 1, title=title, author="", url=raw,
                          status="submitted", state="pending"))
    if not 1 <= len(items) <= 500:
        raise HTTPException(422, "Submit between 1 and 500 book URLs per build.")
    options = Options(catalog=catalog, host="", zim="Batch", preserve_translations=True,
                      review_anthologies=True)
    return _submit(options, "analysis", items)


def _submit(options, phase, items):
    key = uuid4().hex
    job = dict(id=key, created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
               options=options.model_dump(), phase=phase, items=items)
    with _lock, closing(_store()) as conn:
        _start(conn, job)
    return f"/ui/library/build?job={key}"


def _index(conn, client, root, language, authors, refresh):
    prefix = f"lang_{language}" if language else "full"
    if len(authors) == 1:
        try:
            names = _fetch(conn, client, root + "authors.js", refresh, index=True)
            ids = [str(row[1]) for row in names if len(row) >= 2 and _normal(row[0]) in authors
                   and str(row[1]).isdigit()]
            if len(ids) == 1:
                suffix = f"_{prefix}" if language else ""
                url = f"{root}auth_{ids[0]}{suffix}_by_popularity.js"
                return url, _fetch(conn, client, url, refresh, index=True)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise
    url = f"{root}{prefix}_by_popularity.js"
    try:
        return url, _fetch(conn, client, url, refresh, index=True)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 404:
            raise
        url = f"{root}{prefix}_by_title.js"
        return url, _fetch(conn, client, url, refresh, index=True)


def catalog_rows(root, language="", refresh=False):
    with closing(_store()) as conn, httpx.Client(timeout=30) as client:
        return _index(conn, client, root, language, set(), refresh)[1]


def collection_review(catalog: str = "", author: str = "", language: str = "en", limit: int = 30):
    """Expose collection evidence and review links, not write or approval actions."""
    base = f"http://{cfg['host']}:{cfg['port']}/ui/library"
    if not catalog:
        return {"collections": [{"id": c["id"], "name": c["label"]} for c in db.list_catalogs()],
                "collections_url": base + "/collections"}
    key = db._catalog_info(catalog)["id"]
    report = scan(key)
    titles = {b["id"]: b["title"] for b in report["books"]}
    limit = min(100, max(limit, 1))
    result = {
        "collection": key, "books": len(titles), "summary": report["summary"],
        "issues": [{"title": b["title"], "issues": b["issues"], "url": f"{base}/{key}:{b['id']}"}
                   for b in report["books"] if b["issues"]][:limit],
        "pairs": [{"titles": [titles[i] for i in pair["ids"]], "kind": pair["kind"],
                   "overlap": pair["overlap"]} for pair in report["pairs"][:limit]],
        "review_url": f"{base}/collections?catalog={key}&health=true#health",
    }
    if key in db.list_writable_catalogs():
        result["build_url"] = base + "/build?" + urlencode(dict(catalog=key, author=author, language=language))
    if author.strip():
        host, zim = source_defaults(key)
        if not host or not zim:
            result["discovery_error"] = "Choose a Gutenberg archive in Build Collection."
        else:
            options = Options(catalog=key, host=host, zim=zim, author=author, language=language.lower(), limit=limit)
            job = {"options": options.model_dump()}
            with closing(_store()) as conn, httpx.Client(timeout=30) as client:
                _discover(conn, client, job)
            result.update(index=job["index"], counts=job["counts"], candidates=job["items"])
    return result


def _discover(conn, client, job):
    opt = job["options"]
    root = f"{opt['host']}/content/{opt['zim']}/"
    authors = {_normal(a) for a in opt["author"].splitlines() if a.strip()}
    url, raw = _index(conn, client, root, opt["language"], authors, opt["refresh"])
    job["index"] = url
    with db.db_connection(opt["catalog"]) as library:
        existing = library.execute("SELECT title,author,source,source_id FROM books").fetchall()
    owned = {edition_key(b["source"], b["source_id"]) for b in existing}
    extracted = {match[1] for b in existing
                 if (match := re.fullmatch(r"gutenberg:(\d+):.+", b["source_id"] or ""))}
    works = {_normal(b["title"]) for b in existing}
    items, seen, counts = [], set(), Counter()
    for entry in raw:
        if not isinstance(entry, list) or len(entry) < 4:
            counts["malformed"] += 1
            continue
        title, author, flags, number = entry[:4]
        if not isinstance(title, str) or not title.strip() or not isinstance(author, str) or not str(number).isdigit():
            counts["malformed"] += 1
            continue
        if (authors and _normal(author) not in authors) or _normal(opt["title"]) not in _normal(title):
            continue
        number = int(number)
        if number in seen:
            continue
        seen.add(number)
        slug = quote(title.strip().replace("/", "-")[:230], safe="")
        source = f"{root}{slug}.{number}"
        if edition_key("kiwix", source) in owned:
            state = "present"
        elif not re.fullmatch(r"1[01]{2}", str(flags)):
            state = "no HTML"
        else:
            state = "pending"
        status = "new edition" if _normal(title) in works else "missing"
        if str(number) in extracted:
            status = "partially collected"
        elif INDEX_TITLE.search(title):
            status = "index"
        counts[state if state != "pending" else status] += 1
        if state == "pending" and len(items) < opt["limit"]:
            items.append(dict(number=number, title=title.strip(), author=author.strip(),
                              url=source, status=status, state=state))
    job.update(items=items, counts=dict(counts), phase="choose" if items else "report")


def _analyse(conn, client, job, item):
    opt = job["options"]
    parsed = _fetch(conn, client, item["url"], opt["refresh"] or bool(item.get("error")))
    language = parsed.get("language")
    if opt["language"] and language and language.lower().split("-")[0] != opt["language"]:
        raise ValueError(f"Expected {opt['language']} text, found {language}")
    book = dict(title=parsed.get("title") or item["title"], author=parsed.get("author") or item["author"],
                source="kiwix" if urlsplit(item["url"]).path.startswith("/content/") else "web",
                source_id=item["url"], language=parsed.get("language") or opt["language"] or None,
                year=parsed.get("year"), genre=parsed.get("genre"), metadata=parsed.get("metadata") or {},
                body=db._strip_page_markers(parsed["body"]))
    result = cached_assessment(book)
    item.update(score=result["score"], issues=result["issues"], info=result["info"], words=result["words"],
                language=book["language"], error=None)
    if result["errors"]:
        item.update(state="failed", error="; ".join(result["errors"]))
        return
    with conn:
        conn.execute("INSERT OR REPLACE INTO staged VALUES(?,?,?)",
                     (job["id"], item["number"], _pack([book, result])))
    item["state"] = "ready"


def _staged(conn, job, item):
    row = conn.execute("SELECT payload FROM staged WHERE job=? AND number=?",
                       (job["id"], item["number"])).fetchone()
    return _unpack(row[0])


def _recommend(conn, job, stop):
    opt = job["options"]
    existing = scan(opt["catalog"])["books"]
    ready = sorted((i for i in job["items"] if i["state"] == "ready"),
                   key=lambda i: (i["score"], i["words"]), reverse=True)
    candidates = []
    for item in ready:
        if stop.is_set():
            return
        result = _staged(conn, job, item)[1]
        item.update(matches=[], group=item["number"], recommended=item["score"] >= opt["min_score"]
                    and item["status"] != "partially collected"
                    and not any(w.startswith(("Gutenberg index:", "Possible audiobook")) for w in result["warnings"]))
        for other, peer in [(b, None) for b in existing] + candidates:
            match = compare(result, other)
            if not match:
                continue
            kind = match["kind"]
            name = f"#{peer['number']}" if peer else f"existing {other['id']}"
            item["matches"].append(f"{kind} with {name}: {other['title']} "
                                   f"({match['overlap']:.0%} overlap, score {other['score']})")
            if peer:
                item["group"] = peer["group"]
            elif kind in ("edition", "adaptation", "translation", "exact"):
                item["status"] = "new edition"
            if kind == "partial" and peer and not match["keeper"]:
                peer["recommended"] = False
                peer["matches"].append(f"Partial text: compare longer #{item['number']}")
            if (kind in ("exact", "same source")
                    or (kind == "partial" and match["keeper"])
                    or (kind == "translation" and not opt["preserve_translations"])
                    or (kind == "anthology" and opt["review_anthologies"])):
                item["recommended"] = False
            elif kind == "edition" and not opt["include_editions"] and (peer or match["keeper"]):
                item["recommended"] = False
        candidates.append((result, item))
    job["items"].sort(key=lambda i: (i.get("group", float("inf")), -i.get("score", 0)))
    job["phase"] = "approval"


def _import(conn, job, item):
    catalog = job["options"]["catalog"]
    if catalog not in db.list_writable_catalogs():
        raise ValueError("Destination no longer writable")
    try:
        book = db.add_imported_book(catalog=catalog, **_staged(conn, job, item)[0])
        item.update(state="imported", book=book["route_id"], error=None)
    except db.DuplicateEdition:
        item.update(state="present", error=None)


def _run(key, stop):
    try:
        with closing(_store()) as conn, httpx.Client(timeout=30, follow_redirects=True) as client:
            job = _load(conn, key)
            try:
                phase = job["phase"]
                if phase == "discovery":
                    _discover(conn, client, job)
                else:
                    for item in job["items"]:
                        if stop.is_set():
                            return
                        if item["state"] != ("pending" if phase == "analysis" else "approved"):
                            continue
                        try:
                            if phase == "analysis":
                                _analyse(conn, client, job, item)
                            else:
                                _import(conn, job, item)
                        except (httpx.HTTPError, ValueError, sqlite3.Error, zlib.error, OSError) as exc:
                            item.update(state="failed" if phase == "analysis" else "import error", error=str(exc))
                        _save(conn, job)
                    if phase == "analysis":
                        _recommend(conn, job, stop)
                    else:
                        job["phase"] = "report"
            except (httpx.HTTPError, ValueError, sqlite3.Error, zlib.error, OSError) as exc:
                job["error"] = str(exc)
            _save(conn, job)
            if job["phase"] == "report" and not any(i["state"] == "import error" for i in job["items"]):
                with conn:
                    conn.execute("DELETE FROM staged WHERE job=?", (key,))
    finally:
        with _lock:
            _active.pop(key, None)


def _start(conn, job):
    key = job["id"]
    job.pop("error", None)
    _save(conn, job)
    stop = threading.Event()
    _active[key] = stop
    threading.Thread(target=_run, args=(key, stop), daemon=True, name=f"library-build-{key}").start()


def _transition(job, action, selected):
    phase = job["phase"]
    if phase in _steps and action == "resume":
        return
    choices = {
        ("choose", "analyse"): ("pending", "pending", "analysis"),
        ("approval", "retry"): ("failed", "pending", "analysis"),
        ("approval", "approve"): ("ready", "approved", "import"),
        ("report", "retry"): ("import error", "approved", "import"),
        ("report", "skip"): ("import error", "skipped", "import"),
    }
    if (phase, action) not in choices:
        raise HTTPException(409, "This step has already changed")
    before, after, next_phase = choices[phase, action]
    for item in job["items"]:
        if item["state"] == before:
            if item["number"] in selected:
                item["state"] = after
            elif action not in ("retry", "skip"):
                item["state"] = "skipped"
        elif action == "approve" and item["state"] == "failed":
            item["state"] = "skipped"
    job["phase"] = next_phase


def register_builder(app, templates):
    path = "/ui/library/build"

    @app.get(path, include_in_schema=False)
    def build_page(request: Request, catalog: str = "", job: str = "", author: str = "", language: str = "en"):
        with _lock, closing(_store()) as conn:
            current = _load(conn, job) if job else None
            running = job in _active
            history = [json.loads(row[0]) for row in conn.execute("SELECT summary FROM jobs ORDER BY rowid DESC")]
        if catalog and catalog not in db.list_writable_catalogs():
            raise HTTPException(400, "Choose a writable collection.")
        host, zim = source_defaults(catalog) if not job else ("", "")
        return templates.TemplateResponse(request, "library_builder.html", {
            "catalog": catalog, "catalogs": db.list_catalogs(), "host": host, "zim": zim,
            "author": author, "language": language,
            "job": current, "history": history, "running": running,
            "states": Counter(i["state"] for i in current["items"]) if current else {},
        })

    @app.post(path, include_in_schema=False)
    def create_job(options: Annotated[Options, Form()]):
        options.host = options.host.strip().rstrip("/")
        host = urlsplit(options.host)
        if (host.scheme not in ("http", "https") or not host.hostname or host.username or host.query
                or host.fragment or options.zim in (".", "..")):
            raise HTTPException(422, "Provide an HTTP(S) Kiwix server and ZIM name")
        if options.catalog not in db.list_writable_catalogs():
            raise HTTPException(422, "Choose a writable collection")
        if not (options.author.strip() or options.language or options.title.strip()):
            raise HTTPException(422, "Choose an author, language or title filter")
        options.language = options.language.lower()
        return RedirectResponse(_submit(options, "discovery", []), 303)

    @app.post(path + "/{key}", include_in_schema=False)
    def advance(key: str, action: Annotated[str, Form()], selected: Annotated[list[int], Form()] = []):
        with _lock, closing(_store()) as conn:
            job = _load(conn, key)
            if action == "pause" and key in _active:
                _active[key].set()
            elif key in _active:
                raise HTTPException(409, "Build already running")
            else:
                _transition(job, action, set(selected))
                _start(conn, job)
        return RedirectResponse(f"{path}?job={key}", 303)
