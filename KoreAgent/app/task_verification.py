"""Measure saved deliverables, independently of the worker's completion claims."""
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from KoreCommon.datauser_fs import resolve_datauser_path


_TEXT = {".md", ".koredoc", ".txt", ".csv", ".html", ".htm", ".json"}
_URL = re.compile(r"""https?://[^\s<>"')\]]+""", re.I)
_PLACEHOLDER = re.compile(r"\[(?:placeholder|insert\b[^\]]*|todo|tbd)\]|^lorem ipsum\b|^(?:todo|tbd|placeholder)$", re.I)
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*"
_DATE = re.compile(rf"\b(?:\d{{4}}-\d\d?-\d\d?|\d\d?[/.-]\d\d?[/.-]\d{{2,4}}|"
                   rf"{_MONTH} \d{{1,2}},? \d{{4}}|\d{{1,2}} {_MONTH} \d{{4}})\b", re.I)
_BLOCKS = {"article", "section", "div", "p", "li", "header", "footer", "main", "tr", "td", "aside", "nav",
           "h1", "h2", "h3", "h4", "h5", "h6"}
_VOID = {"br", "hr", "img", "input", "meta", "link", "source", "area", "base", "col", "embed", "wbr", "track", "param"}


@dataclass
class _Part:
    words: int = 0
    urls: set[str] = field(default_factory=set)
    dated: bool = False


class _Document(HTMLParser):
    """Track semantic elements and heading-delimited fallback groups in one pass."""

    def __init__(self):
        super().__init__()
        self.total = _Part()
        self.groups = {tag: [] for tag in ("article", "section", "h2", "h1", "p")}
        self.active = {}
        self.stack = []
        self.line = []
        self.has_html = False

    def _begin(self, tag):
        part = _Part()
        self.groups[tag].append(part)
        self.active[tag] = part

    def _flush(self):
        text = "".join(self.line).strip()
        self.line.clear()
        if not text:
            return
        if _PLACEHOLDER.search(text):
            raise ValueError("Blank or placeholder content")
        if re.match(r"^(?:source|link|url|published|publication date|date|byline)\s*:", text, re.I) or _DATE.fullmatch(text):
            return
        count = sum(bool(re.search(r"\w", token)) for token in text.split())
        for part in (self.total, *self.active.values()):
            part.words += count

    def _metadata(self, text):
        urls = {url.rstrip(".,;:").split("#")[0] for url in _URL.findall(text)}
        dated = bool(_DATE.search(text))
        for part in (self.total, *self.active.values()):
            part.urls.update(urls)
            part.dated |= dated

    def handle_starttag(self, tag, attrs):
        self.has_html = True
        if tag in _VOID:
            if tag in {"br", "hr"}:
                self._flush()
            return
        attr = dict(attrs)
        hidden = (bool(self.stack and self.stack[-1][1]) or tag in {"script", "style", "head", "template", "noscript"}
                  or "hidden" in attr or attr.get("aria-hidden") == "true"
                  or bool(re.search(r"(?:display|visibility)\s*:\s*(?:none|hidden)", attr.get("style") or "", re.I)))
        block = tag in _BLOCKS
        if block:
            self._flush()
        if not hidden and tag == "a":
            self._metadata(attr.get("href") or "")
        if not hidden and tag == "time":
            self._metadata(attr.get("datetime") or "")
        excluded = (bool(self.stack and self.stack[-1][2]) or tag in {
            "header", "footer", "aside", "nav", "time", "h1", "h2", "h3", "h4", "h5", "h6",
        } or bool(re.search(r"\b(?:meta|metadata|date|byline|source|author|title)\b", attr.get("class") or "", re.I)))
        if not hidden and tag in self.groups and not (tag == "p" and excluded):
            self._begin(tag)
        self.stack.append((tag, hidden, excluded, block))

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1][0] != tag:
            return
        _, hidden, _, block = self.stack.pop()
        if block:
            self._flush()
        if not hidden and tag in {"article", "section", "p"}:
            self.active.pop(tag, None)

    def handle_data(self, data):
        if self.stack and self.stack[-1][1]:
            return
        self._metadata(data)
        if self.stack and self.stack[-1][2]:
            return
        if self.stack and self.stack[-1][0] == "a" and re.fullmatch(
            r"(?:source(?: link)?|read (?:more|original|article)|original (?:article|source)|link|https?://\S+)", data.strip(), re.I
        ):
            return
        self.line.append(data)

    def parse(self, text, html):
        if html:
            self.feed(text)
            self.close()
            if not self.has_html or any(tag in {"article", "section"} for tag, *_ in self.stack):
                raise ValueError("Missing HTML structure or unclosed article/section")
        else:
            for line in text.splitlines():
                if heading := re.match(r"^(#{1,6})\s+\S", line.strip()):
                    if len(heading[1]) <= 2:
                        self._begin(f"h{len(heading[1])}")
                    continue
                self._metadata(line)
                if re.fullmatch(r"\s*\[(?:source|link)\]\([^)]+\)\s*", line, re.I):
                    continue
                self.line.append(re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line))
                self._flush()
        self._flush()
        if not self.total.words:
            raise ValueError("Blank or placeholder content")

    def parts(self, scope):
        headings = self.groups["h2"] or self.groups["h1"]
        if scope == "section":
            return self.groups["section"] or headings
        return self.groups["article"] or self.groups["section"] or self.groups["h2"] or self.groups["p"] or headings


@dataclass(frozen=True)
class _Check:
    scope: str
    metric: str
    mode: str
    target: int


_NUMBERS = "zero one two three four five six seven eight nine ten eleven twelve".split()
_COUNT = re.compile(
    rf"\b(?:(exactly|at least|at most|approximately|about|around|up to)\s+)?(\d+(?:,\d{{3}})*|{'|'.join(_NUMBERS)})"
    r"(?:\s+|-)(?:(?:distinct|unique|different|relevant|original|visible|summary|separate|readable)[, ]+)*"
    r"(words?|sections?|articles?|stories|summaries|(?:source )?(?:urls?|links?)|sources?)\b"
)
_ITEM = r"(?:article|story|summary|section)"


def _checks(contract):
    """Recognise bounded, explicit quantities. Leave subjective criteria to review."""
    for clause in re.split(r"[.;\n]", contract.lower()):
        for match in _COUNT.finditer(clause):
            mode, number, unit = match.groups()
            if mode in {"approximately", "about", "around", "up to"} or re.search(r"fewer than\s*$", clause[:match.start()]):
                continue
            target = _NUMBERS.index(number) if number in _NUMBERS else int(number.replace(",", ""))
            scope = "document"
            if unit in {"articles", "article", "stories", "summaries", "sections", "section"}:
                metric = "sections" if unit.startswith("section") else "articles"
            else:
                metric = "words" if unit.startswith("word") else "source_urls"
                before, after = clause[:match.start()], clause[match.end():]
                suffix = re.match(rf"\s+(?:summar(?:y|ies)\s+)?(?:(?:for|in)\s+)?(?:each|per|every)\b(?:\s+({_ITEM}))?", after)
                prefix = re.search(rf"\b(?:each|every|per)\b(?:\s+({_ITEM}))?[^;]*$", before)
                qualifier = suffix or prefix
                if qualifier or re.match(r"\s+(?:summar(?:y|ies)|articles?|sections?)\b", after) or re.search(
                    r"\b(?:article|story|section|summary) (?:must (?:have|be|contain)|of|is|has)\s*$", before
                ):
                    named = qualifier and qualifier[1]
                    scope = "section" if named == "section" or (not named and "section" in clause) else "article"
                if not mode and scope == "document" and metric == "source_urls":
                    continue
            yield _Check(scope, metric, mode or "exactly", target)

        if re.search(r"\bboth (?:source )?(?:urls|links)\b", clause):
            yield _Check("document", "source_urls", "at least", 2)
        elif re.search(r"\bsource(?:s| links?| urls?)?\b", clause) and re.search(r"\b(?:each|every|per)\b", clause):
            yield _Check("section" if "section" in clause else "article", "source_urls", "at least", 1)
        if re.search(r"\b(?:unique|distinct|different)\s+(?:source(?:s| links?| urls?)?|urls?|links?)\b|"
                     r"\b(?:sources|urls|links) (?:must be|are) (?:all )?(?:unique|distinct|different)\b|"
                     r"\bno duplicate (?:source|url|link)", clause):
            if re.search(r"\b(?:article|stor(?:y|ies)|summar(?:y|ies)|section)s?\b", contract, re.I):
                yield _Check("section" if "section" in contract.lower() else "article", "unique_sources", "at least", 1)
        if (re.search(r"\b(?:each|every|per)\b", clause) and re.search(r"\bdate\b(?!\s+the\b)", clause)
                and not re.search(r"available|known|possible", clause)):
            yield _Check("section" if "section" in clause else "article", "date", "at least", 1)


def _verify(documents, checks):
    for check in checks:
        seen = set()
        for ref, doc, item in documents:
            parts = [doc.total] if check.scope == "document" else doc.parts(check.scope)
            if not parts:
                raise ValueError(f"{ref}: missing {check.scope} structure for {check.metric} check")
            if check.metric in {"articles", "sections"}:
                for index, group in enumerate(doc.parts(check.metric[:-1]), 1):
                    if not group.words:
                        raise ValueError(f"{ref}: {check.metric[:-1]} {index}: missing content")
            observed = []
            for index, part in enumerate(parts, 1):
                label = ref if check.scope == "document" else f"{ref}: {check.scope} {index}"
                if check.metric == "unique_sources":
                    if seen.intersection(part.urls):
                        raise ValueError(f"{label}: duplicate source URL")
                    seen.update(part.urls)
                actual = {"date": int(part.dated), "source_urls": len(part.urls), "unique_sources": len(part.urls),
                          "words": part.words, "articles": item["articles"], "sections": item["sections"]}[check.metric]
                if ((check.mode == "exactly" and actual != check.target)
                        or (check.mode == "at least" and actual < check.target)
                        or (check.mode == "at most" and actual > check.target)):
                    raise ValueError(f"{label}: measured {actual}; required {check.mode} {check.target} {check.metric}")
                if len(observed) < 100:
                    observed.append(actual)
            item["checks"].append({**vars(check), "observed": observed})


def inspect_files(task, step, *, root=None):
    """Return bounded reviewer measurements or raise ValueError with the failed scope."""
    refs = [ref.reference for ref in getattr(getattr(step, "attempt", None), "evidence_refs", []) if ref.kind == "file"]
    if getattr(step, "output", ""):
        refs.append(step.output)
    refs = list(dict.fromkeys(refs or task.get("outputs", [])))
    organization = task.get("organization") or {}
    deliverable = "\n".join([task.get("deliverable", ""), organization.get("deliverable", "")])
    contract = "\n".join([*(task.get(k, "") for k in ("objective", "criteria", "note")), deliverable,
                          *organization.get("acceptance_checks", [])])
    checks = list(dict.fromkeys(_checks(contract)))
    wants_html = re.search(r"\b(?:html (?:file|report|document|digest|briefing)|valid html)\b", contract, re.I)
    if not refs and (checks or wants_html or re.search(r"\.(?:koredoc|txt|md|csv|html?|json)\b|\b(?:file|html|markdown|csv)\b", deliverable, re.I)):
        raise ValueError("Provide a file evidence reference for the requested output.")
    evidence, documents = [], []
    for ref in refs:
        try:
            path = resolve_datauser_path(ref, root_dir=root)
            if not path.is_file() or not (size := path.stat().st_size):
                raise ValueError("Missing or empty file")
            item = {"path": ref, "bytes": size}
            if path.suffix.lower() in _TEXT:
                if size > 8_000_000:
                    raise ValueError("File too large for automatic text verification")
                text = path.read_text(encoding="utf-8-sig").strip()
                doc = _Document()
                doc.parse(text, path.suffix.lower() in {".html", ".htm"})
                item.update(words=doc.total.words, sections=len(doc.parts("section")), articles=len(doc.parts("article")),
                            source_urls=len(doc.total.urls), checks=[], excerpt=text[:min(3000, 6000 // len(refs))])
                documents.append((ref, doc, item))
            evidence.append(item)
        except (ValueError, OSError) as exc:
            raise ValueError(f"{ref}: {exc}") from exc
    if checks and not documents:
        raise ValueError("Provide a readable text file for the requested measurements.")
    if wants_html and not any(doc.has_html for _, doc, _ in documents):
        raise ValueError("Provide HTML file evidence for the requested output.")
    _verify(documents, checks)
    return evidence
