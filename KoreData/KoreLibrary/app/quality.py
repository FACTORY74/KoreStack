"""Non-destructive, per-collection edition review. Cache is local, not exported."""
import hashlib
import json
import re
import sqlite3
import unicodedata
import zlib
from contextlib import closing
from itertools import combinations
from urllib.parse import unquote

from app import database as db
from app.books import SHORT_WORK_WORDS, edition_key, import_problem, render_book


_VERSION = 3
_SAMPLE = 2048
INDEX_TITLE = re.compile(r"\bindex of (?:the )?project gutenberg|project gutenberg works of .+: an index", re.I)
_WEIGHTS = {"Completeness": 30, "Structure": 20, "Formatting": 15,
            "Encoding": 15, "Metadata": 10, "Links": 10}


def _words(text):
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold())


def _fingerprint(words):
    # A common hash cutoff lets short excerpts and long anthologies be compared
    # at the same sampling rate, independently of word offsets in either book.
    grams = {zlib.crc32(" ".join(words[i:i + 6]).encode()) for i in range(len(words) - 5)}
    return sorted(grams)[:_SAMPLE]


def assess(book):
    body = book.get("body") or ""
    title = book.get("title") or ""
    metadata = book.get("metadata") or {}
    points = _WEIGHTS.copy()
    errors, warnings, info = [], [], []
    problem = import_problem(title, body, book.get("source_id"))
    words = _words(re.sub(r"<[^>\n]+>|\]\([^)\n]+\)", " ", body))
    if problem:
        errors.append(problem)
        points["Completeness"] = 0
    elif len(words) < SHORT_WORK_WORDS:
        warnings.append(f"Short work: under {SHORT_WORK_WORDS} words. Check completeness.")
        points["Completeness"] -= 5
    if INDEX_TITLE.search(title):
        warnings.append("Gutenberg index: check for contents lists or collected text.")
        points["Completeness"] = min(points["Completeness"], 10)
    if re.search(r"(?i)\baudio (?:reading of|recording public domain)", body[:3000]) and len(words) < 5000:
        warnings.append("Possible audiobook listing rather than book text.")
        points["Completeness"] = min(points["Completeness"], 5)
    missing = [k for k in ("author", "year", "language", "genre") if not str(book.get(k) or "").strip()]
    if missing:
        info.append("Missing " + ", ".join(missing))
        points["Metadata"] -= sum(1 if k == "year" else 3 for k in missing)
    clutter = len(re.findall(r"\[\d+\](?!\()|KORE\\?_ANCHOR|&#\d+;", body))
    if clutter > max(15, len(words) // 300) or body.count("](#") > max(100, len(words) // 100):
        warnings.append("Frequent page markers, notes or encoded characters. Check readability.")
        points["Formatting"] -= 6
    if "\ufffd" in body or "\x00" in body:
        warnings.append("Replacement or null characters in text.")
        points["Encoding"] = 0
    headings = len(re.findall(r"(?m)^#{1,4}\s+", body))
    links, broken = set(), []
    if "](#" in body or "href=" in body:
        _, tree = render_book(body)
        links = {unquote(h[1:]) for h in tree.xpath("//a/@href") if h.startswith("#") and len(h) > 1}
        broken = sorted(links - set(tree.xpath("//@id")))
        if broken:
            warnings.append(f"Broken links ({len(broken)}): " + ", ".join(broken[:5]))
            points["Links"] -= max(1, round(10 * len(broken) / len(links)))
    working = len(links) - len(broken)
    if len(words) > 5000 and working < 2:
        points["Structure"] = 14 if headings >= 2 else 5
        if headings < 2:
            warnings.append("Long text without clear section navigation.")
    translator = metadata.get("translator") or metadata.get("translators") or book.get("translator")
    identity = edition_key(book.get("source"), book.get("source_id"))
    return {
        "title": title, "author": book.get("author"), "translator": translator,
        "language": book.get("language"), "edition": list(identity) if identity else None,
        "score": 0 if errors else sum(points.values()), "points": points,
        "errors": errors, "warnings": warnings, "info": info, "issues": errors + warnings,
        "words": len(words), "headings": headings, "links": working,
        "digest": hashlib.sha256(" ".join(words).encode()).hexdigest() if words else None,
        "fingerprint": _fingerprint(words),
    }


def compare(a, b):
    """Return a review suggestion, never a deletion instruction."""
    overlap = 0.0
    ratio = min(a["words"], b["words"]) / max(a["words"], b["words"], 1)
    if a["digest"] and a["digest"] == b["digest"]:
        kind = "exact"
        overlap = 1.0
    elif a["edition"] and a["edition"] == b["edition"]:
        kind = "same source"
    else:
        left, right = a["fingerprint"], b["fingerprint"]
        common = 0
        if left and right:
            cutoff = min(s[-1] if len(s) == _SAMPLE else 2**32 for s in (left, right))
            samples = [{n for n in s if n <= cutoff} for s in (left, right)]
            common = len(samples[0] & samples[1])
            overlap = common / max(1, min(map(len, samples)))
        titles = [" ".join(_words(x["title"])) for x in (a, b)]
        same_work = bool(titles[0]) and titles[0] == titles[1] and a["author"] == b["author"]
        if same_work and any(a[k] and b[k] and a[k] != b[k] for k in ("translator", "language")):
            kind = "translation"
        elif common < 8 or overlap < .55:
            if not same_work:
                return None
            kind = "adaptation"
        elif ratio < .7:
            kind = "partial" if (titles[0] in titles[1] or titles[1] in titles[0]) else "anthology"
        else:
            kind = "edition"
    keeper = int((b["score"], b["words"]) > (a["score"], a["words"]))
    if kind == "partial" and not (a["errors"] or b["errors"]):
        keeper = int(b["words"] > a["words"])
    return {"kind": kind, "overlap": round(overlap, 3), "keeper": keeper}


def _revision(catalog):
    with db.db_connection(catalog) as conn:
        rows = conn.execute("SELECT id, updated_at FROM books ORDER BY id").fetchall()
    return [(r[0], r[1]) for r in rows]


def _signature(rows):
    return hashlib.sha256(json.dumps([_VERSION, rows]).encode()).hexdigest()


def _cache():
    conn = sqlite3.connect(db.DATA_DIR / "quality.sqlite3", timeout=15)
    conn.execute("""CREATE TABLE IF NOT EXISTS reports(
        catalog TEXT PRIMARY KEY, revision TEXT NOT NULL, summary TEXT NOT NULL, report TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS imports(
        digest TEXT PRIMARY KEY, assessment TEXT NOT NULL, created INTEGER NOT NULL)""")
    return conn


def cached_assessment(book):
    """Share the pre-import score with the durable scan without caching the full book."""
    metadata = [book.get(k) or None for k in ("title", "author", "source", "source_id", "year", "language", "genre")]
    key = hashlib.sha256(json.dumps([_VERSION, metadata, book.get("metadata") or {}], sort_keys=True).encode())
    key.update((book.get("body") or "").encode())
    with closing(_cache()) as cache:
        row = cache.execute("SELECT assessment FROM imports WHERE digest=?", (key.hexdigest(),)).fetchone()
        if row:
            return json.loads(row[0])
        assessment = assess(book)
        with cache:
            cache.execute("DELETE FROM imports WHERE created < unixepoch('-1 day')")
            cache.execute("INSERT OR REPLACE INTO imports VALUES(?,?,unixepoch())",
                          (key.hexdigest(), json.dumps(assessment)))
        return assessment


def summaries(catalogs):
    if not (db.DATA_DIR / "quality.sqlite3").exists():
        return
    with closing(_cache()) as cache:
        for cat in catalogs:
            row = cache.execute("SELECT revision, summary FROM reports WHERE catalog=?", (cat["id"],)).fetchone()
            if row and row[0] == _signature(_revision(cat["id"])):
                cat["quality"] = json.loads(row[1])


def scan(catalog):
    """Refresh only changed assessments. Take no library write lock while parsing books."""
    revisions = _revision(catalog)
    signature = _signature(revisions)
    with closing(_cache()) as cache:
        row = cache.execute("SELECT revision, report FROM reports WHERE catalog=?", (catalog,)).fetchone()
        previous = json.loads(row[1]) if row else {}
        if row and row[0] == signature:
            return previous
        old = {b["id"]: b for b in previous.get("books", [])} if previous.get("version") == _VERSION else {}
        books = []
        for key, stamp in revisions:
            if key in old and old[key]["updated_at"] == stamp:
                books.append(old[key])
                continue
            try:
                book = db.get_book(key, catalog=catalog)
                if book is None:
                    raise ValueError("Collection changed during scan. Please scan again.")
                result = cached_assessment(book)
            except (zlib.error, UnicodeDecodeError):
                book = db.get_book(key, catalog=catalog, include_body=False)
                if not book:
                    raise ValueError("Collection changed during scan. Please scan again.")
                result = assess(book)
                result["errors"] = result["issues"] = ["Unreadable compressed body"]
            books.append(dict(result, id=key, updated_at=stamp, notes=bool(book.get("notes"))))
        pairs = []
        for a, b in combinations(books, 2):
            match = compare(a, b)
            if match:
                pairs.append(dict(match, ids=[a["id"], b["id"]]))
        if revisions != _revision(catalog):
            raise ValueError("Collection changed during scan. Please scan again.")
        summary = {
            "score": round(sum(b["score"] for b in books) / len(books)) if books else None,
            "pairs": len(pairs), "issues": sum(bool(b["issues"]) for b in books),
            "checked": db._now(),
        }
        report = dict(version=_VERSION, summary=summary, books=books, pairs=pairs)
        with cache:
            cache.execute("INSERT OR REPLACE INTO reports VALUES(?,?,?,?)",
                          (catalog, signature, json.dumps(summary), json.dumps(report)))
        return report
