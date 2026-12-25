"""Book identity, import checks and offline Markdown rendering."""
import re
from urllib.parse import unquote, urlsplit

import markdown
from lxml import html
from markupsafe import Markup


SHORT_WORK_WORDS = 500


def edition_key(source, source_id):
    """Match Kiwix viewer and content URLs, including older stored relative paths."""
    if not source_id:
        return None
    source = (source or "").strip().lower()
    try:
        url = urlsplit(source_id)
    except ValueError:
        # Manually supplied source IDs can be opaque strings rather than URLs.
        return (source, source_id)
    if source in ("pg", "gutenberg") and re.fullmatch(r"#?\d+", source_id):
        return ("gutenberg", source_id.lstrip("#"), False)
    if url.hostname in ("gutenberg.org", "www.gutenberg.org"):
        number = re.match(r"/(?:ebooks|files|cache/epub)/(\d+)(?:\D|$)", url.path)
        if number:
            return ("gutenberg", number[1], False)
    if source == "kiwix" or url.path.startswith("/content/") or url.path.rstrip("/").endswith("/viewer") and url.fragment:
        path = unquote(url.fragment if url.path.rstrip("/").endswith("/viewer") else url.path)
        path = path.removeprefix("/content/").lstrip("/")
        zim, _, article = path.partition("/")
        article = article.removeprefix("A/")
        if zim.startswith("gutenberg"):
            number = re.search(r"\.(\d+)$", article)
            if number:
                return ("gutenberg", number[1], bool(re.search(r"_cover\.\d+$", article, re.I)))
        return ("kiwix", zim, article.replace("_", " "))
    return (source, url._replace(fragment="").geturl() if url.scheme in ("http", "https") else source_id)


def import_problem(title, body, source_id):
    if not body or not re.search(r"[^\W_]", re.sub(r"<[^>\n]*>", "", body) if "<" in body else body):
        return "No readable book text was found."
    if len(body.split(None, SHORT_WORK_WORDS)) <= SHORT_WORK_WORDS:
        if (re.search(r"(?:^cover|\(cover\))\s*$", title.strip(), re.I)
                or re.search(r"_cover\.\d+(?:$|[?#])", unquote(source_id or ""), re.I)
                or all(re.search(rf"(?im)^\s*{key}\s*$", body) for key in ("Author", "Language", "License", "Popularity"))):
            return "Cover or catalogue page only. Select the full text instead."
    return None


def chapter_sections(body):
    """Use explicit, linked Gutenberg headings; don't split arbitrary prose or code blocks."""
    if not body or "<span id=" not in body:
        return []
    sections = []
    marker = r'<span id="([^"]+)"></span>'
    pattern = rf'(?m)^(?:(`{{3,}}|~{{3,}})|(?:#{{2,3}} +{marker}|{marker}\s*\n#{{2,3}} +)[ \t]*(.+)$)'
    fence = None
    for match in re.finditer(pattern, body):
        if match[1]:
            if not fence:
                fence = match[1]
            elif match[1].startswith(fence):
                fence = None
            continue
        if fence:
            continue
        title = re.sub("<[^>]+>", "", match[4]).strip(" \t\r*_")
        if title:
            sections.append((match.start(), title[:150], match[2] or match[3]))
    if len(sections) < 2:
        return []
    if sections[0][0] > 0:
        sections.insert(0, (0, "Opening pages", ""))
    return sections


def render_book(body, *, chapter_links=None):
    """Allow book formatting and chapter anchors, not executable or remote embedded content."""
    rendered = markdown.markdown(body, extensions=["tables", "sane_lists", "fenced_code"])
    root = html.fragment_fromstring(rendered, create_parent="div")
    allowed = {
        "h1", "h2", "h3", "h4", "h5", "h6", "p", "br", "hr", "span", "div", "a", "blockquote",
        "em", "strong", "i", "b", "del", "sup", "sub", "pre", "code", "ul", "ol", "li", "dl", "dt",
        "dd", "table", "thead", "tbody", "tr", "th", "td", "caption", "abbr", "small", "section",
    }
    for node in list(root.iterdescendants()):
        if not isinstance(node.tag, str) or node.tag in ("script", "style", "iframe", "object", "svg", "math"):
            node.drop_tree()
        elif node.tag not in allowed:
            node.drop_tag()
        else:
            for attr, value in list(node.attrib.items()):
                if attr in ("id", "title", "colspan", "rowspan", "start"):
                    continue
                if attr == "href" and node.tag == "a" and value.startswith(("#", "http://", "https://", "mailto:")):
                    if chapter_links is not None and value.startswith("#"):
                        target = chapter_links.get(unquote(value[1:]))
                        if target:
                            node.set("href", f"?chapter={target}{value}")
                        elif unquote(value[1:]) not in chapter_links:
                            node.set("href", "?" + value)
                    continue
                del node.attrib[attr]
    return Markup(html.tostring(root, encoding="unicode", method="html")), root
