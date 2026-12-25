"""Evidence from stored book text. Character offsets refer to the chunk API, not rendered HTML."""
import re
import unicodedata
from urllib.parse import quote, urlencode

from dbutil import fts_build_query


_HEADING = re.compile(
    r"(?im)^(?:#{1,6}[ \t]+(.+)|((?:chapter|book|part)[ \t]+[\divxlcdm]+(?:[.:\-][^\n]{0,90})?))$"
)
_FOLD = {c: unicodedata.normalize("NFD", chr(c))[0] for c in range(192, 592)}
_HIDDEN = re.compile(r"<[^>\n]*>|\]\([^\n)]*\)")


def book_path(ref):
    return "/ui/library/" + quote(ref, safe=":")


def _jump(text, match):
    # Keep the link inside a single rendered text run, away from Markdown delimiters.
    boundaries = "\n\r*_[\\]`<>|"
    left = text[max(0, match.start() - 45):match.start()]
    right = text[match.end():match.end() + 45]
    left = left[1 + max(left.rfind(c) for c in boundaries):]
    right = right[:min((right.index(c) for c in boundaries if c in right), default=len(right))]
    return (left + text[match.start():match.end()] + right).strip().lstrip("# ").strip()[:180]


def matches(blocks, q, context_chars=300, *, whole_words=True):
    """Only inflate through the requested match, keeping overlap and the last heading."""
    terms = []
    excluded = [False]
    negate = False
    for token in re.findall(r'"[^"]+"|NOT|[()]', fts_build_query(q)):
        if token == "NOT":
            negate = True
            continue
        if token == "(":
            excluded.append(negate or excluded[-1])
        elif token == ")":
            excluded.pop()
        elif not negate and not excluded[-1]:
            terms.append(token[1:-1])
        negate = False
    if not terms:
        return
    alternatives = [r"\s+".join(map(re.escape, term.translate(_FOLD).split()))
                    for term in sorted(terms, key=len, reverse=True)]
    expr = "|".join(alternatives)
    pattern = re.compile(r"(?<![^\W_])(?:" + expr + r")(?![^\W_])" if whole_words else expr, re.I)
    half = context_chars // 2
    overlap = max(map(len, terms)) + context_chars + 256
    text = chapter = ""
    skipped = resume = 0
    for block, final in blocks:
        text += block
        # Preserve raw character positions through folding and hidden link removal.
        visible = _HIDDEN.sub(lambda token: "\0" * len(token.group()), text).translate(_FOLD)
        headings = iter(_HEADING.finditer(text))
        heading = next(headings, None)
        while match := pattern.search(visible, max(resume - skipped, 0)):
            if not final and match.end() + half > len(text):
                break
            start, end = max(0, match.start() - half), min(len(text), match.end() + half)
            start += len(text[start:end]) - len(text[start:end].lstrip())
            passage = text[start:end].rstrip()
            literal = text[match.start():match.end()]
            snippet = f"{text[start:match.start()]}[{literal}]{text[match.end():end]}".strip()
            snippet = ("..." if skipped or start else "") + snippet + ("..." if not final or end < len(text) else "")
            while heading and heading.start() <= match.start():
                chapter = heading[1] or heading[2]
                heading = next(headings, None)
            yield {
                "snippet": snippet, "quote": passage, "offset_chars": skipped + start,
                "length_chars": len(passage), "match_offset": skipped + match.start(),
                "chapter": _HIDDEN.sub("", chapter).strip(" \t#*_[`\r")[:160], "jump": _jump(text, match),
            }
            resume = skipped + end
        cut = max(0, len(text) - overlap)
        while heading and heading.start() < cut:
            chapter = heading[1] or heading[2]
            heading = next(headings, None)
        skipped += cut
        text = text[cut:]


def cite(book, evidence, base=""):
    path = base.rstrip("/") + book_path(book["route_id"])
    chapter = evidence["chapter"]
    offset = evidence["offset_chars"]
    label = ", ".join(str(v) for v in (book.get("author"), book["title"], book.get("year"), chapter,
                                        f'{book["route_id"]} · char {offset}') if v)
    return {
        **evidence, "citation": label, "book_url": path,
        "chapter_url": path + "?" + urlencode({"passage": chapter}) if chapter else None,
        "passage_url": path + "?" + urlencode({"passage": evidence["jump"]}),
    }
