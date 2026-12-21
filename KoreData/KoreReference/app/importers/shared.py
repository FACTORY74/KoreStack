# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Shared HTML processing helpers for KoreReference importers.
#
# Provides table extraction from HTML, noise removal (scripts, styles, nav elements),
# and FTS text building so all importer backends produce consistent clean text.
#
# Related modules:
#   - app/importers/kiwix.py  -- calls shared helpers during article crawl
# MARK: FUNCTIONS
# Function inventory:
# - fix_spacing: Implements the fix spacing operation for this module.
# - _clean_table: Implements the  clean table operation for this module.
# - table_to_fts_text: Implements the table to fts text operation for this module.
# - _inside_table: Implements the  inside table operation for this module.
# - _inside_list: Implements the  inside list operation for this module.
# - remove_noise: Implements the remove noise operation for this module.
# - extract_facts: Extracts facts for this module.
# - _serialize_list: Implements the  serialize list operation for this module.
# - extract_article_html: Extracts article html for this module.
# ====================================================================================================
import json
import re
from copy import deepcopy
from typing import Optional

from bs4 import BeautifulSoup
from KoreCommon.math_text import mathml_source

_PUNCT_SPACE_RE = re.compile(r' +([,\.;:!?])')
_EDIT_RE = re.compile(r'\s*\[edit\]\s*$', re.IGNORECASE)

TABLE_OPEN  = "<<<TABLE>>>"
TABLE_CLOSE = "<<<ENDTABLE>>>"
_ALLOWED_TABLE_TAGS  = frozenset({"table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption"})
_ALLOWED_TABLE_ATTRS = frozenset({"colspan", "rowspan", "scope"})

_NOISE_SELECTOR = (
    "sup.reference, sup:has(a[href*='#cite_note']), .reference, .reflist, .navbox, .sidebar, "
    ".thumb, .gallery, .mw-editsection, #toc, "
    ".hatnote, .noprint, style, script, "
    ".redirectMsg, .mw-redirectedfrom"
)


def fix_spacing(text: str) -> str:
    """Remove spurious spaces before punctuation introduced by get_text(separator=' ')."""
    return _PUNCT_SPACE_RE.sub(r'\1', text)


_TAG_RE = re.compile(r'<[^>]+>')


def _clean_table(tbl_tag) -> str:
    """Return structural-only HTML for a table: no class, style, or id attributes."""
    tbl = deepcopy(tbl_tag)
    # Process root element AND all descendants (find_all skips the root itself)
    for tag in [tbl] + tbl.find_all(True):
        if tag.name not in _ALLOWED_TABLE_TAGS:
            tag.unwrap()
            continue
        for attr in list(tag.attrs.keys()):
            if attr not in _ALLOWED_TABLE_ATTRS:
                del tag.attrs[attr]
    return str(tbl)


def table_to_fts_text(table_html: str) -> str:
    """Strip all HTML tags from a table block, leaving only cell text for FTS indexing."""
    return _TAG_RE.sub(' ', table_html)


def _inside_table(el) -> bool:
    return any(p.name == "table" for p in el.parents)


def _inside_list(el) -> bool:
    return any(p.name in ("ul", "ol") for p in el.parents)


def _formula_source(tag) -> str:
    for node in [tag, *tag.select("[data-mw]")]:
        if node.has_attr("data-mw"):
            try:
                source = json.loads(node["data-mw"])["body"]["extsrc"]
                if isinstance(source, str) and source.strip():
                    return source
            except (KeyError, TypeError, ValueError):
                pass
    annotation = tag.select_one('annotation[encoding="application/x-tex"]')
    if annotation:
        return annotation.get_text(strip=True)
    fallback = tag.select_one("math[alttext], img[alt]")
    if fallback is not None:
        return fallback.get("alttext") or fallback.get("alt", "")
    return tag.get("alttext") or tag.get("alt", "")


def _preserve_math(soup: BeautifulSoup) -> None:
    for tag in soup.select('.mwe-math-element, [typeof~="mw:Extension/math"], math, img.tex'):
        if not tag.parent or tag.find_parent(["math", "annotation"]):
            continue
        source = " ".join(_formula_source(tag).split())
        if not source:
            math = tag if tag.name == "math" else tag.find("math")
            source = mathml_source(str(math)) if math else ""
        definition = tag.find_parent("dd")
        if definition and not definition.find(["p", "dl", "ul", "ol", "table"]):
            # Keep the whole definition, not just the isolated formula inside it.
            definition.name = "p"
            if definition.get_text(strip=True) != tag.get_text(strip=True):
                definition = None
        block = definition or tag.get("display") == "block" or tag.select_one('math[display="block"]')
        if source:
            text  = r"\[" + source + r"\]" if block else r"\(" + source + r"\)"
        else:
            text = tag.get_text(" ", strip=True)
        if not tag.find_parent(["p", "li", "td", "th", "h2", "h3", "h4"]):
            paragraph = soup.new_tag("p")
            paragraph.string = text
            tag.replace_with(paragraph)
        else:
            tag.replace_with(text)
    for tag in soup.select("sub, sup"):
        value = tag.get_text(strip=True)
        if not value:
            continue
        alphabet = "0123456789+-=()"
        scripts  = "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾" if tag.name == "sup" else "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎"
        if all(ch in alphabet for ch in value):
            text = value.translate(str.maketrans(alphabet, scripts))
        else:
            text = ("^" if tag.name == "sup" else "_") + "(" + value + ")"
        parent = tag.parent
        tag.replace_with(text)
        parent.smooth()


def remove_noise(soup: BeautifulSoup) -> None:
    """Decompose navigation, reference, caption, and other non-content tags in-place."""
    for tag in soup.select(_NOISE_SELECTOR):
        tag.decompose()
    _preserve_math(soup)


def extract_facts(soup: BeautifulSoup) -> list[list[str]]:
    """Extract key-value fact rows from infoboxes, then decompose them from the tree."""
    facts: list[list[str]] = []
    for infobox in soup.select(".infobox"):
        for row in infobox.find_all("tr"):
            th = row.find("th")
            td = row.find("td")
            if th and td:
                label = fix_spacing(th.get_text(" ", strip=True))
                value = fix_spacing(td.get_text(" ", strip=True))
                if label and value:
                    facts.append([label, value])
        infobox.decompose()
    return facts


def _serialize_list(el, depth: int = 0) -> list[str]:
    """Recursively serialize a ul/ol element to indented '* '/'# '-prefixed lines."""
    marker = "  " * depth + ("* " if el.name == "ul" else "# ")
    lines: list[str] = []
    for li in el.find_all("li", recursive=False):
        li_copy = deepcopy(li)
        for sub in li_copy.find_all(["ul", "ol"]):
            sub.decompose()
        item_text = fix_spacing(li_copy.get_text(separator=" ", strip=True))
        if item_text:
            lines.append(marker + item_text)
        for sub in li.find_all(["ul", "ol"], recursive=False):
            lines.extend(_serialize_list(sub, depth + 1))
    return lines


def extract_article_html(content_div) -> tuple[str, Optional[str]]:
    """Build body text and summary from a BeautifulSoup content element.

    Encodes headings inline as ``== Heading ==`` so that sections can be
    derived from body at read time — avoiding duplicate storage.

    Caller must have already:
      - Removed noise tags via remove_noise()
      - Rewritten internal <a> hrefs to [[wikilink]] markup
      - Extracted and decomposed infoboxes via extract_facts()
    """
    body_parts: list[str] = []
    for el in content_div.find_all(["p", "ul", "ol", "h2", "h3", "h4", "table"]):
        if _inside_table(el):
            continue
        if el.name in ("h2", "h3", "h4"):
            heading = _EDIT_RE.sub('', el.get_text(strip=True))
            body_parts.append(f"== {heading} ==")
        elif el.name == "table":
            body_parts.append(f"{TABLE_OPEN}{_clean_table(el)}{TABLE_CLOSE}")
        elif el.name in ("ul", "ol"):
            if _inside_list(el):
                continue
            items = _serialize_list(el)
            if items:
                body_parts.append("\n".join(items))
        else:  # p
            if _inside_list(el):
                continue  # content captured via parent li.get_text()
            text = fix_spacing(el.get_text(separator=" ", strip=True))
            if text:
                body_parts.append(text)
    body = "\n\n".join(body_parts)

    summary: Optional[str] = None
    for el in content_div.find_all("p"):
        text = fix_spacing(el.get_text(separator=" ", strip=True))
        if text:
            summary = text
            break

    return body, summary
