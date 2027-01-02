from __future__ import annotations

import hashlib
import json
import re
import uuid

from KoreFile import Workspace
from .config import TEMPLATES_FILE
from .store import validate_node


_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


def _seed(name: str, description: str, kind: str, inputs: list[dict], outputs: list[str], code: str = "", config: dict | None = None) -> dict:
    return {
        "id":          "template_" + re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_"),
        "name":        name,
        "description": description,
        "node": {
            "id":       "template_node",
            "label":    name,
            "kind":     kind,
            "config":   config or {},
            "position": {"x": 0, "y": 0},
            "inputs":   inputs,
            "outputs":  [{"name": item} for item in outputs],
            "code":     code,
        },
    }


_SAVED_SEARCH = r'''SEARCH = "AINews"          # KoreData saved search name
LIMIT  = 20

result = api_post("koredatagateway", "/api/savedsearches/" + SEARCH + "/run", {}, timeout=30)
items  = result.get("results", [])[:LIMIT]

outputs["results"] = items
outputs["count"]   = len(items)
outputs["text"]    = "\n\n".join(
    "{} ({}, {})\n{}\n{}".format(i.get("title", ""), i.get("source", ""), i.get("published_at", ""), i.get("snippet", ""), i.get("url", ""))
    for i in items
)
'''

_DEDUPE = r'''items = inputs["results"]

lines = "\n".join(
    "{}: {} | {}".format(n, i.get("title", ""), (i.get("snippet", "") or "")[:160].replace("\n", " "))
    for n, i in enumerate(items)
)
prompt = (
    "Below are numbered news items. Group items that report the SAME underlying story or event. "
    "Reply with JSON only: a list of groups, each group a list of item numbers. "
    "Every number must appear in exactly one group; unique stories are single-item groups.\n\n" + lines
)

reply = llm(prompt, timeout=120)
groups = json.loads(reply[reply.find("["):reply.rfind("]") + 1])

seen, kept, removed = set(), [], 0
for g in groups:
    g = [n for n in g if isinstance(n, int) and 0 <= n < len(items) and n not in seen]
    if not g:
        continue
    seen.update(g)
    kept.append(dict(items[g[0]], also_reported_by=[{"source": items[n].get("source"), "url": items[n].get("url")} for n in g[1:]]))
    removed += len(g) - 1

for n, i in enumerate(items):
    if n not in seen:
        kept.append(dict(i, also_reported_by=[]))

outputs["results"] = kept
outputs["count"]   = len(kept)
outputs["removed"] = removed
'''

_REFERENCE = r'''def enc(s):
    return "".join(
        c if (c.isalnum() or c in "-_.~") else "".join("%{:02X}".format(b) for b in c.encode("utf-8"))
        for c in s
    )

pick    = api_get("korereference", "/api/articles/random")
title   = pick["title"]
article = api_get("korereference", "/api/articles/" + enc(title), timeout=30)

slug = "".join(c if (c.isalnum() or c in "-_ ") else "_" for c in title).strip().replace(" ", "_")[:80]
FILE = "KoreNetworks/output/reference_" + slug + ".md"

write_text(FILE, "# " + title + "\n\n" + (article.get("body") or article.get("summary") or "") + "\n")

outputs["title"] = title
outputs["path"]  = FILE
outputs["words"] = article.get("word_count")
'''

_READ_FILE = r'''FILE = inputs["path"] or "KoreNetworks/output/notes.md"   # relative to the datauser folder

if not exists(FILE):
    raise RuntimeError("File not found: " + FILE)

text = read_text(FILE)
outputs["text"]  = text
outputs["chars"] = len(text)
'''

_WRITE_JSON = r'''FILE  = inputs["path"] or "KoreNetworks/output/data.json"   # relative to the datauser folder
value = inputs["value"]

if isinstance(value, str):
    value = json.loads(value)

write_json(FILE, value)
outputs["path"] = FILE
'''

_WRITE_TEXT = r'''FILE = inputs["path"] or "KoreNetworks/output/output.txt"   # relative to the datauser folder

write_text(FILE, str(inputs["text"]))
outputs["path"] = FILE
'''

_MD_TO_HTML = r'''md = inputs["text"]

def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def inline(s):
    s = esc(s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", s)
    s = re.sub(r"!\[([^\]]*)\]\(([^)\s]+)\)", r'<img src="\2" alt="\1">', s)
    s = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", r'<a href="\2">\1</a>', s)
    return s

out, para, items, kind, code = [], [], [], "", None

def flush():
    if para:
        out.append("<p>" + " ".join(para) + "</p>")
        del para[:]
    if items:
        out.append("<" + kind + ">" + "".join("<li>" + i + "</li>" for i in items) + "</" + kind + ">")
        del items[:]

for line in md.splitlines():
    if code is not None:
        if line.strip().startswith("```"):
            out.append("<pre><code>" + esc("\n".join(code)) + "</code></pre>")
            code = None
        else:
            code.append(line)
        continue
    stripped = line.strip()
    if stripped.startswith("```"):
        flush()
        code = []
        continue
    head   = re.match(r"^(#{1,6})\s+(.*)$", stripped)
    bullet = re.match(r"^[-*+]\s+(.*)$", stripped)
    number = re.match(r"^\d+[.)]\s+(.*)$", stripped)
    if not stripped:
        flush()
    elif head:
        flush()
        n = len(head.group(1))
        out.append("<h{0}>{1}</h{0}>".format(n, inline(head.group(2))))
    elif re.match(r"^(---+|\*\*\*+)$", stripped):
        flush()
        out.append("<hr>")
    elif stripped.startswith(">"):
        flush()
        out.append("<blockquote>" + inline(stripped.lstrip("> ")) + "</blockquote>")
    elif bullet or number:
        want = "ul" if bullet else "ol"
        if items and kind != want:
            flush()
        kind = want
        items.append(inline((bullet or number).group(1)))
    else:
        if items:
            flush()
        para.append(inline(stripped))
flush()
if code is not None:
    out.append("<pre><code>" + esc("\n".join(code)) + "</code></pre>")

outputs["html"] = "\n".join(out)
'''

_MEDIAWIKI_TABLES = r'''
import html

def parse_table(source):
    rows = []
    row_pattern = re.compile(r"<tr\b[^>]*>(.*?)</tr\s*>", re.IGNORECASE | re.DOTALL)
    cell_pattern = re.compile(r"<(th|td)\b([^>]*)>(.*?)</\1\s*>", re.IGNORECASE | re.DOTALL)
    for row_match in row_pattern.finditer(source):
        cells = []
        for cell_match in cell_pattern.finditer(row_match.group(1)):
            text = re.sub(r"<br\b[^>]*>", " ", cell_match.group(3), flags=re.IGNORECASE)
            text = re.sub(r"</(?:p|div|li)\s*>", " ", text, flags=re.IGNORECASE)
            text = re.sub(r"<[^>]*>", "", text)
            text = re.sub(r"\s+", " ", html.unescape(text)).strip()
            cell = {
                "header": cell_match.group(1).lower() == "th",
                "content": inline(text),
            }
            for name in ("rowspan", "colspan"):
                span_match = re.search(
                    r"\b" + name + r"\s*=\s*(?:\"(\d+)\"|'(\d+)'|(\d+))",
                    cell_match.group(2),
                    re.IGNORECASE,
                )
                if span_match:
                    span = int(next(value for value in span_match.groups() if value is not None))
                    if span > 1:
                        cell[name] = span
            cells.append(cell)
        if cells:
            rows.append(cells)
    if not rows:
        raise ValueError("A marked MediaWiki table contained no rows")
    return {"type": "table", "rows": rows}

table_sources = []
table_pattern = re.compile(r"<<<TABLE>>>(.*?)<<<ENDTABLE>>>", re.DOTALL)

def replace_table(match):
    table_sources.append(match.group(1))
    return "\n__KORE_MEDIAWIKI_TABLE_" + str(len(table_sources) - 1) + "__\n"

src = table_pattern.sub(replace_table, src)
if "<<<TABLE>>>" in src or "<<<ENDTABLE>>>" in src:
    raise ValueError("Unmatched MediaWiki table marker")
'''

_MEDIAWIKI_TO_JSON = r'''src = str(inputs.get("content") or "")

def inline(source):
    return math_json(source, wiki_text)

def wiki_text(source):
    nodes = []
    buffer = []

    def flush():
        if buffer:
            text = "".join(buffer)
            if text:
                nodes.append({"type": "text", "text": text})
            del buffer[:]

    token = re.compile(r"\[\[([^\]]+)\]\]|('{2,5})(.+?)\2")
    pos = 0
    for match in token.finditer(source):
        buffer.append(source[pos:match.start()])
        flush()
        if match.group(1) is not None:
            target, separator, label = match.group(1).partition("|")
            target = target.strip()
            label = (label if separator else target).strip()
            nodes.append({"type": "link", "target": target, "text": label})
        else:
            marks = match.group(2)
            kind = {
                2: "italic",
                3: "bold",
                5: "bold_italic",
            }.get(len(marks))
            if kind is None:
                buffer.append(match.group(0))
            else:
                nodes.append({"type": kind, "content": inline(match.group(3))})
        pos = match.end()
    buffer.append(source[pos:])
    flush()
    return nodes

blocks = []
paragraph = []
items = []
ordered = None

def flush_paragraph():
    if paragraph:
        blocks.append({"type": "paragraph", "content": inline(" ".join(paragraph))})
        del paragraph[:]

def flush_list():
    nonlocal ordered
    if items:
        blocks.append({"type": "list", "ordered": ordered, "items": list(items)})
        del items[:]
    ordered = None

''' + _MEDIAWIKI_TABLES + r'''

for line in src.splitlines():
    stripped = line.strip()
    if not stripped:
        flush_paragraph()
        flush_list()
        continue

    table_match = re.fullmatch(r"__KORE_MEDIAWIKI_TABLE_(\d+)__", stripped)
    if table_match:
        flush_paragraph()
        flush_list()
        blocks.append(parse_table(table_sources[int(table_match.group(1))]))
        continue

    heading = re.match(r"^(={2,6})\s*(.*?)\s*\1$", stripped)
    item = re.match(r"^([*#])\s+(.+)$", stripped)
    if heading:
        flush_paragraph()
        flush_list()
        blocks.append({
            "type": "heading",
            "level": len(heading.group(1)),
            "content": inline(heading.group(2)),
        })
    elif item:
        flush_paragraph()
        is_ordered = item.group(1) == "#"
        if items and ordered != is_ordered:
            flush_list()
        ordered = is_ordered
        items.append(inline(item.group(2)))
    else:
        flush_list()
        paragraph.append(stripped)

flush_paragraph()
flush_list()

outputs["document"] = {
    "format": "mediawiki",
    "source_chars": len(src),
    "blocks": blocks,
}
outputs["chars"] = len(src)
'''

_MEDIAWIKI_TO_HTML = r'''src = str(inputs.get("content") or "")

def inline(source):
    return math_html(source, wiki_text)

def wiki_text(source):
    text = (source.replace("&", "&amp;").replace("<", "&lt;")
                  .replace(">", "&gt;").replace('"', "&quot;"))

    def wikilink(match):
        target, separator, label = match.group(1).partition("|")
        return (label if separator else target).strip()

    text = re.sub(r"\[\[([^\]]+)\]\]", wikilink, text)
    text = re.sub(r"'{5}(.+?)'{5}", r"<strong><em>\1</em></strong>", text)
    text = re.sub(r"'{3}(.+?)'{3}", r"<strong>\1</strong>", text)
    return re.sub(r"'{2}(.+?)'{2}", r"<em>\1</em>", text)

out, paragraph, items = [], [], []
kind = ""
in_refs = False
SMALL = ' style="font-size:12px;color:#666"'

def flush_paragraph():
    if paragraph:
        out.append("<p>" + " ".join(paragraph) + "</p>")
        paragraph.clear()

def flush_list():
    if items:
        out.append("<" + kind + (SMALL if in_refs else "") + ">" +
                   "".join("<li>" + item + "</li>" for item in items) +
                   "</" + kind + ">")
        items.clear()

def render_table(source):
    table = parse_table(source)
    parts = ['<table border="1" cellpadding="6" cellspacing="0" width="100%" '
             'style="border-collapse:collapse;width:100%;margin:12px 0;'
             'font-size:14px;line-height:1.4">']
    caption = re.search(r"<caption\b[^>]*>(.*?)</caption\s*>", source, re.IGNORECASE | re.DOTALL)
    if caption:
        text = html.unescape(re.sub(r"<[^>]*>", "", caption.group(1))).strip()
        if text:
            parts.append('<caption style="padding:6px;text-align:left;font-weight:bold">' +
                         inline(text) + "</caption>")
    parts.append("<tbody>")
    for row in table["rows"]:
        parts.append("<tr>")
        for cell in row:
            tag = "th" if cell["header"] else "td"
            spans = "".join(' ' + name + '="' + str(cell[name]) + '"'
                            for name in ("rowspan", "colspan") if name in cell)
            style = "border:1px solid #cbd5e1;padding:6px 8px;text-align:left;vertical-align:top"
            if cell["header"]:
                style += ";background-color:#f1f5f9;font-weight:bold"
            parts.append("<" + tag + spans + ' style="' + style + '">' +
                         cell["content"] + "</" + tag + ">")
        parts.append("</tr>")
    parts.append("</tbody></table>")
    return "".join(parts)

''' + _MEDIAWIKI_TABLES + r'''

for line in src.splitlines():
    stripped = line.strip()
    if not stripped:
        flush_paragraph()
        flush_list()
        continue

    table = re.fullmatch(r"__KORE_MEDIAWIKI_TABLE_(\d+)__", stripped)
    if table:
        flush_paragraph()
        flush_list()
        out.append(render_table(table_sources[int(table.group(1))]))
        continue

    if in_refs and stripped.startswith("#"):
        stripped = "# " + re.sub(r"^#+\s*\^?\s*", "", stripped)
    wikihead = re.match(r"^(={2,6})\s*(.*?)\s*\1$", stripped)
    mdhead = re.match(r"^(#{1,6})\s+(.+)$", stripped)
    if in_refs and stripped.startswith("# "):
        wikihead = mdhead = None
    if wikihead or mdhead:
        flush_paragraph()
        flush_list()
        heading = wikihead or mdhead
        level = len(heading.group(1))
        title = heading.group(2)
        in_refs = bool(re.fullmatch(r"references|notes|footnotes|citations",
                                   title.strip(), re.IGNORECASE)) and level > 1
        if in_refs:
            out.append("<h4" + SMALL + ">" + inline(title) + "</h4>")
        else:
            out.append("<h" + str(level) + ">" + inline(title) + "</h" + str(level) + ">")
        continue

    bullet = re.match(r"^\*\s+(.+)$", stripped)
    number = re.match(r"^#\s+(.+)$", stripped)
    if bullet or number:
        flush_paragraph()
        want = "ul" if bullet else "ol"
        if items and kind != want:
            flush_list()
        kind = want
        items.append(inline((bullet or number).group(1)))
        continue

    flush_list()
    paragraph.append(inline(stripped))
    if in_refs:
        flush_paragraph()

flush_paragraph()
flush_list()
outputs["html"] = "\n".join(out)
outputs["chars"] = len(outputs["html"])
'''

_COMMS_SEND = r'''CONNECTION = "My connection"          # KoreComms connection name

ifaces = api_get("korecomms", "/api/interfaces")
iface  = next((i for i in ifaces if i["name"].casefold() == CONNECTION.casefold()), None)
if iface is None:
    raise RuntimeError("KoreComms connection not found: " + CONNECTION)

content = inputs["content"]
if not isinstance(content, str):
    content = json.dumps(content, ensure_ascii=False)

outputs["result"] = api_post("korecomms", "/api/send", {
    "interface_id": iface["id"],
    "subject":      str(inputs["subject"]),
    "content":      content,
})
'''

DEFAULT_TEMPLATES: list[dict] = [
    _seed("KoreData saved search", "Run a saved search and output its items", "python", [], ["results", "count", "text"], _SAVED_SEARCH),
    _seed("Deduplicate stories", "LLM groups duplicate stories by index; original items and URLs are kept", "python", [{"name": "results", "default": []}], ["results", "count", "removed"], _DEDUPE),
    _seed("Random reference article", "Write a random KoreReference article to a Markdown file", "python", [], ["title", "path", "words"], _REFERENCE),
    _seed("Read file", "Read a text file from the datauser folder", "python", [{"name": "path", "default": ""}], ["text", "chars"], _READ_FILE),
    _seed("Write JSON file", "Write a value as JSON to the datauser folder", "python", [{"name": "value", "default": None}, {"name": "path", "default": ""}], ["path"], _WRITE_JSON),
    _seed("Write text file", "Write a string to the datauser folder", "python", [{"name": "text", "default": ""}, {"name": "path", "default": ""}], ["path"], _WRITE_TEXT),
    _seed("Markdown to HTML", "Basic Markdown to HTML conversion", "python", [{"name": "text", "default": ""}], ["html"], _MD_TO_HTML),
    _seed("MediaWikiToJSON", "Convert MediaWiki headings, lists, links, emphasis, and KoreReference tables into a structured document", "python", [{"name": "content", "default": ""}], ["document", "chars"], _MEDIAWIKI_TO_JSON),
    _seed("MediaWiki to HTML", "Render MediaWiki articles and tables as email-compatible HTML", "python", [{"name": "content", "default": ""}], ["html", "chars"], _MEDIAWIKI_TO_HTML),
    _seed("KoreComms send", "Send a subject and content through a named KoreComms connection", "python", [{"name": "subject", "default": ""}, {"name": "content", "default": ""}], ["result"], _COMMS_SEND),
    _seed("Summarise text", "LLM summary as bullet points", "llm", [{"name": "text"}], ["response"], "", {"prompt_template": "Summarise the following in a few concise bullet points:\n\n{text}", "model": ""}),
    _seed("Extract JSON", "LLM turns text into a JSON object (reply is text, parse it downstream)", "llm", [{"name": "text"}], ["response"], "", {"prompt_template": "Extract the key facts from the text below as a single JSON object. Reply with JSON only.\n\n{text}", "model": ""}),
]


def _read() -> list[dict]:
    try:
        data = Workspace(TEMPLATES_FILE.parent.parent).read_json(TEMPLATES_FILE)
    except (OSError, json.JSONDecodeError):
        return []
    items = data.get("templates") if isinstance(data, dict) else None
    return [item for item in items if isinstance(item, dict) and isinstance(item.get("node"), dict)] if isinstance(items, list) else []


def _write(templates: list[dict]) -> None:
    Workspace(TEMPLATES_FILE.parent.parent).write_text(TEMPLATES_FILE, json.dumps({"templates": templates}, indent=2) + "\n")


def current_wiki_code(code: str) -> str:
    """Upgrade only exact stock copies, including blocks saved inside networks."""
    if "def inline(source):" not in code:
        return code
    digest = hashlib.sha256(code.replace("\r\n", "\n").encode()).hexdigest()
    if digest == "eb807dd846a506b6fade7690bd06b114c8ce9e9765114fcbe68aef3320699ed1":
        return _MEDIAWIKI_TO_HTML
    if digest in {
        "ba17e9192f73e70b8cf0504ace4bb73dd26a9da81da60aaff73243df5341eb4f",
        "6d6d8780cb20cef274838ca86c7f2dd009812ae28675d9c381f6c1bfe30cdc89",
        "533dd6c945da25bd8b5183bdbc92dc5b453474a0ea408883f0c800f33dc38d1f",
    }:
        return _MEDIAWIKI_TO_JSON
    return code


def list_templates() -> list[dict]:
    if not Workspace(TEMPLATES_FILE.parent.parent).exists(TEMPLATES_FILE):
        _write(DEFAULT_TEMPLATES)
    templates = _read()
    for item in templates:
        node = item["node"]
        if node.get("code"):
            node["code"] = current_wiki_code(node["code"])
    return templates


def add_template(node: object, name: str = "", description: str = "") -> dict:
    clean = validate_node(node)
    template = {
        "id":          f"template_{uuid.uuid4().hex[:10]}",
        "name":        (name or clean["label"]).strip() or clean["label"],
        "description": description.strip() or f"{clean['kind']} block",
        "node":        {**clean, "position": {"x": 0, "y": 0}},
    }
    _write(list_templates() + [template])
    return template


def delete_template(template_id: str) -> None:
    if not _SAFE_ID.fullmatch(template_id):
        raise ValueError("Invalid template id")
    current = list_templates()
    remaining = [item for item in current if item.get("id") != template_id]
    if len(remaining) == len(current):
        raise FileNotFoundError(template_id)
    _write(remaining)
