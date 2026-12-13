"""Deterministic comparison of article candidates; no network or model calls."""
import json
import re

from bs4 import BeautifulSoup
import trafilatura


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
    return max(candidates, key=lambda item: (
        article_quality(item[1], title, source=item[0])["quality"], len(item[1].split())
    ))


def extract_article(html: str, url: str = "", *, formatted: str = "", title: str = "") -> dict:
    result = trafilatura.bare_extraction(
        html, url=url or None, include_comments=False, include_tables=True, as_dict=True
    ) or {}
    soup = BeautifulSoup(html, "html.parser")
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
    for tag in soup.select("nav, aside, footer, script, style, form, noscript"):
        tag.decompose()
    container = soup.find("article") or soup.select_one("main, [role=main]")
    if container:
        candidates.append(("semantic", container.get_text(" ", strip=True)))
    method, text = best_text(candidates, title)
    return {**result, "title": title, "text": text, "extraction_method": method}


def article_quality(text: str, title: str = "", published: str = "", source: str = "") -> dict:
    words = re.findall(r"\w+", (text or "").casefold())
    count = len(words)
    unique = set(words)
    terms = {w for w in re.findall(r"\w+", (title or "").casefold()) if len(w) > 3}
    boilerplate = sum((text or "").lower().count(p) for p in (
        "accept cookies", "privacy policy", "sign in", "subscribe now", "enable javascript",
    ))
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
    return {"quality": round(min(score, count / 100, .45 if source == "summary" else 1), 3),
            "word_count": count, "quality_reasons": reasons, "extraction_method": source}
