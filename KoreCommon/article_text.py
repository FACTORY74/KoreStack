"""Deterministic comparison of article candidates; no network or model calls."""
import json
import re

from bs4 import BeautifulSoup
import trafilatura


ARTICLE_BODY_SELECTOR = (
    '[itemprop~="articleBody"], .article-body, .article__body, .article-content, '
    '.entry-content, .wp-block-post-content, .post-content, .td-post-content, .story-body, .story-content'
)
_CLUTTER = (
    'nav, aside, footer, form, noscript, iframe, button, [role="navigation"], '
    '#comments, #respond, .comments, .comment-list, .comments-area, .comment-respond, '
    '.related, .related-posts, .related-articles, .recommended-articles, .read-more, '
    '.share-buttons, .social-share, .sharedaddy, .post-sharing, .addtoany_share_save_container, '
    '.ad, .ads, .ad-slot, .advert, .advertisement, .adsbygoogle, .newsletter-signup, .cookie-banner'
)
_RSS_FOOTER = re.compile(r"(?:^|\n)The post [^\n]+ (?:first appeared on|appeared first on) [^\n]+$", re.I)


def _body_text(container) -> str:
    for block in container.select("p, h2, h3, h4, h5, h6, li, blockquote, br, div, tr"):
        block.insert_before("\n")
        block.insert_after("\n")
    lines = (" ".join(line.split()) for line in container.get_text(" ").splitlines())
    return "\n\n".join(line for line in lines if line)


def embedded_text(value: str) -> str:
    if not re.search(r"</?[a-zA-Z][^>]*>", value):
        return value.strip()
    soup = BeautifulSoup(value, "html.parser")
    for tag in soup.select(_CLUTTER + ", script, style"):
        tag.decompose()
    text = _body_text(soup)
    return _RSS_FOOTER.sub("", text).strip()


def _article_bodies(node):
    if isinstance(node, list):
        for child in node:
            yield from _article_bodies(child)
    elif isinstance(node, dict):
        body = node.get("articleBody")
        if isinstance(body, str):
            yield body
        for key in ("@graph", "mainEntity"):
            yield from _article_bodies(node.get(key))


def best_text(candidates: list[tuple[str, str]], title: str = "") -> tuple[str, str]:
    def rank(item):
        method, text = item
        stats = article_quality(text, title, source=method)
        score = stats["quality"]
        # Prefer a publisher's body over a similarly scored page, but not a teaser.
        if (method in ("article_body", "json_ld", "embedded") and stats["word_count"] >= 200
                and "boilerplate" not in stats["quality_reasons"]):
            score += .08
        return score, stats["word_count"]

    return max(candidates, key=rank)


def extract_article(html: str | BeautifulSoup, url: str = "", *, formatted: str = "", title: str = "") -> dict:
    """Extract from raw HTML or consume an already parsed, mutable document."""
    soup = html if isinstance(html, BeautifulSoup) else BeautifulSoup(html, "html.parser")
    clutter = soup.select(_CLUTTER)
    for tag in clutter:
        tag.decompose()
    cleaned = str(soup) if clutter or isinstance(html, BeautifulSoup) else html
    result  = trafilatura.bare_extraction(
        cleaned, url=url or None, include_comments=False, include_tables=True, as_dict=True
    ) or {}
    heading = soup.select_one("h1, title")
    title = result.get("title") or title or (heading.get_text(" ", strip=True) if heading else "")
    candidates = [("trafilatura", result.get("text") or "")]
    if formatted:
        candidates.append(("formatted", formatted))
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.get_text())
        except json.JSONDecodeError:
            continue
        candidates.extend(("json_ld", body.strip()) for body in _article_bodies(data))
    for tag in soup.select("script, style"):
        tag.decompose()
    bodies = [_body_text(body) for body in soup.select(ARTICLE_BODY_SELECTOR)]
    candidates.extend(("article_body", body) for body in bodies if body)
    # When two extractors agree on a short story, the surrounding page can
    # only win points for extra text such as share controls and author bios.
    extracted = (result.get("text") or "").split()
    if not any(len(body.split()) >= 200 or (len(extracted) >= 100 and body.split() == extracted)
               for body in bodies):
        container = soup.find("article") or soup.select_one("main, [role=main]")
        if container:
            candidates.append(("semantic", _body_text(container)))
    method, text = best_text(candidates, title)
    return {**result, "title": title, "text": text, "extraction_method": method}


def article_quality(text: str, title: str = "", published: str = "", source: str = "") -> dict:
    words = re.findall(r"\w+", (text or "").casefold())
    count = len(words)
    unique = set(words)
    terms = {w for w in re.findall(r"\w+", (title or "").casefold()) if len(w) > 3}
    lowered = (text or "").casefold()
    boilerplate = sum(p in lowered for p in (
        "accept cookies", "privacy policy", "subscribe now", "enable javascript",
        "leave a reply", "related articles", "related posts", "previous article", "next article",
        "share on facebook", "share on twitter", "cookie settings", "post a comment",
    ))
    boilerplate += bool(re.search(r"\bsign in\b", lowered))
    reasons = []
    if count < 50:
        reasons.append("short" if count else "empty")
    if boilerplate:
        reasons.append("boilerplate")
    if source == "summary":
        reasons.append("summary only")
    if terms and not terms.intersection(unique):
        reasons.append("no headline overlap")
    structure = len(re.findall(r"[.!?](?:\s|$)|\n\n", text or ""))
    score = (
        .25 * min(count / 400, 1)
        + .20 * min(structure / 8, 1)
        + .15 * len(terms & unique) / max(len(terms), 1)
        + .15 / (1 + boilerplate)
        + .10 * min(len(unique) / max(count * .4, 1), 1)
        + .10 * bool(published)
        + .05 * (source not in ("", "summary"))
    )
    # Long comment threads can otherwise earn maximum length and vocabulary scores.
    if boilerplate >= 2:
        score -= .15
    return {"quality": round(max(0, min(score, count / 100, .45 if source == "summary" else 1)), 3),
            "word_count": count, "quality_reasons": reasons, "extraction_method": source}
