"""Discover editorial links and distinguish a story from a page of teasers."""

import json
import re
from datetime import datetime, timezone
from itertools import islice
from urllib.parse import unquote_plus, urljoin, urlsplit

from bs4 import BeautifulSoup

from KoreCommon.article_text import ARTICLE_BODY_SELECTOR


_EXCLUDED_PATH = re.compile(
    r"/(?:contact(?:-us)?|privacy(?:-policy)?|terms(?:-of-use)?|cookies?(?:[-_](?:notice|policy))?|"
    r"account|log-?in|sign-?(?:up|in)|register|subscribe|subscriptions?|newsletters?|"
    r"authors?|contributors?|staff|tags?|category|categories|topics?|search|page|archives?|"
    r"advertise|ads?|advertorials?|sponsored(?:-content)?|native|partner-content|branded-content|"
    r"white-?papers?|webinars?|events?|jobs?|shop|videos?|podcasts?|galleries|feed|rss)(?:/|$)"
    r"|\.(?:jpg|jpeg|png|gif|svg|webp|mp[34]|pdf|zip|xml|json|css|js|docx?)$", re.I,
)
_ABOUT = re.compile(r"/about(?:-us)?(?:/|$)", re.I)
_EDITORIAL = re.compile(r"/(?:articles?|stories|story|posts?|news)/", re.I)
_TRACKING = re.compile(r"^(?:utm_.*|fbclid|gclid|msclkid|mc_cid|mc_eid|ref_src)$", re.I)
_PROMOTION = re.compile(
    r"^(?:sponsored(?: content| post| by)?|paid (?:post|content|partnership)|advertorial|"
    r"advertisement|partner content|branded content|white ?paper|promoted content)(?:\s*[:|]|$)"
    r"|^(?:sponsored|presented|paid for) by\s+", re.I,
)
_CLUTTER = (
    'nav, footer, aside, form, [role="navigation"], [hidden], template, noscript, '
    '.menu, .navbar, .breadcrumb, .breadcrumbs, .pagination, .social-share, .share-buttons, '
    '.wp-block-jetpack-sharing-buttons, .social-links, .sharing, .share-tools, '
    '.ad, .ads, .ad-slot, .dfp-ad, .advert, .advertisement, .adsbygoogle, [data-ad-slot], '
    '.sponsored, .sponsored-content, .tag-sponsored, .advertorial, .native-ad, .partner-content, '
    '.promo, .newsletter-signup, .subscribe-box, .cookie-banner, .related-posts, .related-articles, '
    '.ad-container, .ad-wrapper, .ad-unit, .ad-banner, .advertising, .in-article-ad, '
    '[id^="div-gpt-ad"], [data-ad-unit], a[rel~="sponsored"]'
)
_CARD = 'article, .wp-block-post, .story-card, .news-card, .post-card, [itemtype$="Article"]'
_DATE = re.compile(r"/(20\d\d)[/-](\d\d)[/-](\d\d)/")


def site_url(base: str, href: str) -> str:
    """Resolve publisher links, preserving query parameters that identify stories."""
    try:
        origin = urlsplit(base)
        target = urlsplit(urljoin(base, href.strip()))
        if (target.scheme not in ("http", "https") or target.username is not None
                or not target.hostname or target.port != origin.port
                or target.hostname.removeprefix("www.") != origin.hostname.removeprefix("www.")):
            return ""
    except ValueError:
        return ""
    query = "&".join(part for part in target.query.split("&")
                     if not _TRACKING.match(unquote_plus(part.partition("=")[0])))
    return target._replace(scheme=origin.scheme, netloc=origin.netloc,
                           path=target.path or "/", query=query, fragment="").geturl()


def story_url(base: str, href: str) -> str:
    url = site_url(base, href)
    path = urlsplit(url).path
    if _EXCLUDED_PATH.search(path):
        return ""
    # An editorial hierarchy can include an about section above the story slug.
    about = _ABOUT.search(path)
    if about and (not _EDITORIAL.search(path[:about.start() + 1]) or not path[about.end():].strip("/")):
        return ""
    return url


def _prune(soup: BeautifulSoup) -> None:
    for tag in soup.select(_CLUTTER):
        tag.decompose()


def discover(soup: BeautifulSoup, base: str) -> tuple[list[str], list[str]]:
    """Rank stories by editorial evidence, date and then original page order."""
    for card in soup.select(_CARD):
        if card.parent and (card.select_one('a[rel~="sponsored"], .sponsor-label, .sponsored-label')
                            or any(_PROMOTION.match(label) for label in islice(card.stripped_strings, 3))):
            card.decompose()
    _prune(soup)
    for tag in soup.select('header, [role="banner"]'):
        if tag.parent and not tag.find_parent(["article", "main"]):
            tag.decompose()

    ranked   = {}
    sections = []
    rejected = {site_url(base, base)}
    for anchor in soup.select("a[href]"):
        url = story_url(base, anchor["href"])
        if not url or url in rejected:
            continue
        parts = urlsplit(url)
        label = anchor.get_text(" ", strip=True) or anchor.get("aria-label", "")
        rel   = set(anchor.get("rel", []))
        if rel & {"author", "tag", "sponsored", "next", "prev", "ugc"} or _PROMOTION.match(label):
            rejected.add(url)
            ranked.pop(url, None)
            continue
        heading = anchor.find_parent(["h1", "h2", "h3", "h4"]) or anchor.find(["h1", "h2", "h3", "h4"])
        dated   = _DATE.search(parts.path)
        slug    = parts.path.rstrip("/").split("/")[-1]
        words   = len(label.split())
        story   = (dated or "bookmark" in rel or words >= 4 or len(re.split("[-_]", slug)) >= 4
                   or (words >= 2 and ("-" in slug or any(ch.isdigit() for ch in slug)))
                   or (words >= 2 and (heading or anchor.find_parent("article")))
                   or re.search(r"/(?:articles?|stories|story|posts?|news)/[^/]+/?$", parts.path, re.I)
                   or re.search(r"(?:^|&)(?:id|p|story|article)=\w+", parts.query, re.I))
        if not story:
            if label and not parts.query and parts.path != "/" and words <= 3:
                sections.append(url)
            continue
        score = 3 * bool(heading) + 2 * (words >= 5) + 2 * bool(dated) + bool(anchor.find_parent("main"))
        rank  = (score, "".join(dated.groups()) if dated else "")
        ranked[url] = max(rank, ranked.get(url, rank))

    stories = sorted(ranked, key=ranked.get, reverse=True)
    sections = [url for url in dict.fromkeys(sections) if url not in ranked and url not in rejected]
    return stories, sections


def _article_data(node):
    if isinstance(node, list):
        for item in node:
            yield from _article_data(item)
    elif isinstance(node, dict):
        if node.get("articleBody") or re.search(r"Article|BlogPosting", str(node.get("@type", ""))):
            yield node
        for key in ("@graph", "mainEntity"):
            yield from _article_data(node.get(key))


def _prose_words(container) -> int:
    return sum(len(p.get_text(" ", strip=True).split()) for p in container.find_all("p") if not p.find_parent("a"))


def _header_date(main) -> str:
    """Read a standalone date beside a publication label, not dates quoted in prose."""
    labels = list(islice(main.stripped_strings, 16))
    for i, label in enumerate(labels):
        if label.casefold().rstrip(":") not in {"published", "publication date", "published on"}:
            continue
        for value in labels[max(0, i - 1):i] + labels[i + 1:i + 2]:
            for fmt in ("%d %b %Y", "%d %B %Y", "%B %d, %Y", "%b %d, %Y", "%Y-%m-%d"):
                try:
                    return datetime.strptime(value.replace(".", ""), fmt).date().isoformat()
                except ValueError:
                    continue
    return ""


def article_info(soup: BeautifulSoup, url: str) -> dict | None:
    """Remove page furniture and reject promotions and repeated story grids."""
    if soup.select_one('body.sponsored, main.sponsored, article.sponsored h1, article.advertorial h1'):
        return None
    _prune(soup)
    for related in soup.select(".related, .related-stories, .recommended-articles"):
        related.decompose()
    main    = soup.select_one('main, [role="main"]') or soup
    for panel in main.select(":scope > div, :scope > section"):
        if (panel.find("a") and panel.find("p") and _prose_words(panel) < 80
                and re.match(r"^(subscribe|sign up|join)\b.{0,35}\bnewsletter\b",
                             panel.p.get_text(" ", strip=True), re.I)):
            panel.decompose()
    heading = main.find("h1")
    primary = heading.find_parent("article") if heading and not heading.find_parent("a") else None
    # News publishers often mark every recommendation as another article.
    # Only narrow the scope when the headline owns a substantial story.
    if primary and len(main.select("article h1")) == 1 and _prose_words(primary) >= 80:
        for other in main.find_all("article"):
            if other is not primary and other.parent and primary not in other.descendants:
                other.decompose()
        main = primary
    marked_article = soup.select_one('meta[property="og:type"][content="article"]')
    if marked_article and heading and not primary and not heading.find_parent("a"):
        # Some publishers use <article> only for recommendations below the main prose.
        for card in main.select(_CARD):
            if card.parent and not card.find("h1") and card.find("a", href=True) and _prose_words(card) < 80:
                card.decompose()
    single_body = len(main.select(ARTICLE_BODY_SELECTOR)) == 1
    if not single_body and (len(main.select(_CARD)) >= 3 or len(main.select("h2 a, h3 a, a h2, a h3")) >= 5):
        return None
    if heading and any(_PROMOTION.match(label) for label in islice(heading.parent.stripped_strings, 4)):
        return None
    if main.select_one('.sponsor-label, .sponsored-label, [itemprop="sponsor"]'):
        return None
    structured = {}
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            structured = next(_article_data(json.loads(script.get_text())), {})
        except (ValueError, RecursionError):
            continue
        if structured:
            break
    canonical = soup.select_one('link[rel="canonical"][href]')
    canonical = story_url(url, canonical["href"]) if canonical else ""
    published = soup.select_one('meta[property="article:published_time"], meta[itemprop="datePublished"]')
    timestamp = main.select_one('time[datetime]')
    date      = ((published and published.get("content")) or structured.get("datePublished")
                 or (timestamp and timestamp.get("datetime")) or _header_date(main))
    title     = (heading.get_text(" ", strip=True) if heading else "") or structured.get("headline")
    marked    = bool(structured or single_body or (heading and heading.find_parent("article"))
                     or marked_article)
    if main is primary:
        entries = main.select("div.entry")
        if len(entries) == 1 and len(entries[0].select("p")) >= 2:
            # Keep the story separate from the standfirst, sharing links and author biography.
            entry = entries[0].extract()
            entry["itemprop"] = "articleBody"
            main.clear()
            main.append(entry)
    for paragraph in main.find_all("p"):
        if paragraph.find("a") and re.match(r"Read the full (?:story|article)\b", paragraph.get_text(strip=True), re.I):
            paragraph.decompose()
    return {
        "title":     title if isinstance(title, str) else "",
        "date":      str(date),
        "canonical": canonical if canonical and (urlsplit(canonical).path != "/" or urlsplit(canonical).query) else url,
        "marked":    marked,
        "prose":     _prose_words(main),
    }


def publication_time(*values: str) -> str:
    for value in values:
        try:
            date = datetime.fromisoformat(value)
        except (ValueError, TypeError):
            continue
        if date.tzinfo:
            date = date.astimezone(timezone.utc)
        return date.strftime("%Y-%m-%d %H:%M:%S")
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
