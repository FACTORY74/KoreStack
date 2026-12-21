"""Selectable maths for MediaWiki documents, HTML email and plain text."""
import html
import re
import unicodedata
from functools import lru_cache
from xml.etree import ElementTree as ET


_FORMULA = re.compile(r"\\\((.+?)\\\)|\\\[(.+?)\\\]|<math\b[^>]*>(.+?)</math>", re.I | re.S)
_SPACE   = re.compile(r"\s+")
_STYLES  = {"mstyle", "math", "mrow", "mtd", "mpadded"}
_ALIGNED = re.compile(r"\\begin\{(alignedat|aligned)\}(.*?)\\end\{\1\}", re.S)


def _aligned_rows(tex):
    # Kiwix may wrap the environment in both a display-style and a grouping brace.
    tex = re.sub(r"\\(?:display|text)style\b", "", tex).strip()
    for _ in range(2):
        if not (tex.startswith("{") and tex.endswith("}")):
            break
        tex = tex[1:-1].strip()
    match = _ALIGNED.fullmatch(tex)
    if not match:
        return None
    rows = match[2]
    if match[1] == "alignedat":
        rows = re.sub(r"^\s*\{\d+\}", "", rows)
    return re.sub(r"(?<!\\)&", "", rows)


def _group(value):
    return value if len(value) == 1 or value.isnumeric() else "(" + value + ")"


def _render(node, rich):
    name = node.tag.rsplit("}", 1)[-1]
    if name in ("mi", "mn", "mo", "mtext", "ms"):
        value = node.text or ""
        if re.search(r"\\[A-Za-z]+", value):
            raise ValueError("Unsupported command")
        return html.escape(value) if rich else value
    if name == "mspace":
        return " "
    if name == "semantics":
        return _render(node[0], rich)
    parts = [_render(child, rich) for child in node]
    if name in _STYLES:
        return "".join(parts)
    if name in ("msup", "msub", "msubsup", "munder", "mover", "munderover"):
        result = parts[0]
        if name == "mover" and parts[1] in ("¯", "‾", "―"):
            return (f'<span style="text-decoration:overline">{result}</span>' if rich else f"overline({result})")
        if name not in ("msup", "mover"):
            result += f"<sub>{parts[1]}</sub>" if rich else "_" + _group(parts[1])
        if name not in ("msub", "munder"):
            result += f"<sup>{parts[-1]}</sup>" if rich else "^" + _group(parts[-1])
        return result
    if name == "mfrac":
        a, b = parts
        if not rich:
            return _group(a) + "/" + _group(b)
        return (f'<span style="display:inline-block;vertical-align:middle;text-align:center">'
                f'<span style="display:block;border-bottom:1px solid;padding:0 3px">{a}</span>'
                f'<span style="display:none">/</span><span style="display:block;padding:0 3px">{b}</span></span>')
    if name in ("msqrt", "mroot"):
        index = parts[1] if name == "mroot" else ""
        body  = parts[0] if index else "".join(parts)
        if not rich:
            return f"root({index}, {body})" if index else f"√({body})"
        prefix = f"<sup>{index}</sup>" if index else ""
        return f'{prefix}√<span style="border-top:1px solid">({body})</span>'
    if name == "mtr":
        return ", ".join(parts)
    if name == "mtable":
        if node.get("data-aligned"):
            if not rich:
                return "\n".join(parts)
            return '<span style="display:inline-block;text-align:left">' + "<br>".join(parts) + "</span>"
        if not rich:
            return "[" + "; ".join(parts) + "]"
        return '<span style="display:inline-block;vertical-align:middle;text-align:center">' + "<br>".join(parts) + "</span>"
    raise ValueError("Unsupported MathML element")


def mathml_source(markup):
    """Recover the common structural operators when a publisher omitted TeX."""
    def source(node):
        name = node.tag.rsplit("}", 1)[-1]
        if name == "semantics":
            return source(node[0])
        if name == "annotation":
            return ""
        if not len(node):
            return node.text or ""
        parts = [source(child) for child in node]
        if name == "mfrac":
            return r"\frac{%s}{%s}" % tuple(parts)
        if name == "msqrt":
            return r"\sqrt{%s}" % "".join(parts)
        if name == "mroot":
            return r"\sqrt[%s]{%s}" % (parts[1], parts[0])
        if name in ("msub", "msup", "msubsup", "munder", "mover", "munderover"):
            op = "^" if name in ("msup", "mover") else "_"
            return parts[0] + op + "{" + parts[1] + "}" + ("^{" + parts[2] + "}" if len(parts) == 3 else "")
        if name == "mtable":
            return r"\begin{matrix}" + r"\\".join(parts) + r"\end{matrix}"
        return ("&" if name == "mtr" else "").join(parts)

    try:
        return " ".join(source(ET.fromstring(markup)).split())
    except (TypeError, IndexError, ET.ParseError, RecursionError):
        return ""


@lru_cache(maxsize=512)
def render_formula(tex, display=False):
    """Generate only fixed markup. Unknown syntax remains readable and escaped."""
    from latex2mathml.converter import convert

    source = re.sub(r"\\(?:display|text)style\b", "", tex).strip().replace(r"\.", ".")
    try:
        if len(source) > 4096 or re.search(r"\\(?:def|gdef|newcommand|renewcommand|newenvironment)\b", source):
            raise ValueError("Unsupported formula")
        # MediaWiki inserts spaces that prevent single-letter alphabet conversion.
        expression = re.sub(r"\\(mathbb|mathcal)\s+(?=\{[a-zA-Z]\})", r"\\\1", source)
        rows = _aligned_rows(expression)
        if rows is not None:
            # Keep the row breaks, but not the alignment tabs or column count.
            expression = r"\begin{matrix}" + rows + r"\end{matrix}"
        tree  = ET.fromstring(convert(expression))
        if rows is not None:
            table = tree.find(".//{*}mtable")
            if table is None:
                raise ValueError("Missing equation rows")
            table.set("data-aligned", "true")
            display = True
        plain = _render(tree, False)
        rich  = _render(tree, True)
        if not plain.strip():
            raise ValueError("Empty expression")
    except Exception:
        plain, rich = source, html.escape(source)
    style = "font-family:Cambria Math,serif;line-height:1.5"
    if display:
        style += ";display:block;text-align:center;margin:10px 0"
    label = html.escape(plain, quote=True)
    return plain, f'<span role="math" aria-label="{label}" style="{style}">{rich}</span>'


def _legacy_annotations(text):
    """Older imports sometimes stored both flattened MathML and its TeX annotation."""
    start = 0
    for marker in re.finditer(r"\{\s*\\displaystyle\b", text):
        if marker.start() < start:
            continue
        depth = 1
        # A row break (two backslashes) does not escape the next opening brace.
        for token in re.finditer(r"\\.|[{}]", text[marker.end():marker.end() + 4096]):
            depth += (token[0] == "{") - (token[0] == "}")
            if not depth:
                end = marker.end() + token.start()
                break
        if depth:
            continue
        prefix = text[start:marker.start()]
        tex    = text[marker.end():end].strip()
        rich   = render_formula(tex)[1]
        visual = html.unescape(re.sub(r"<[^>]*>", "", rich.replace('<span style="display:none">/</span>', "")))
        # Older MathML flattened styled letters (e.g. blackboard bold) to plain ones.
        compact = "".join(visual.split())
        if 0 < len(compact) <= 256:
            for spelling in dict.fromkeys((compact, unicodedata.normalize("NFKC", compact))):
                pattern = r"(?<!\w)" + r"[ \t\u2061]*".join(map(re.escape, spelling)) + r"[ \t]*\Z"
                prefix, removed = re.subn(pattern, "", prefix)
                if removed:
                    break
        yield prefix
        yield r"\(" + tex + r"\)"
        start = end + 1
    yield text[start:]


def math_parts(text):
    """Split before wiki emphasis, link parsing or HTML escaping."""
    if r"\displaystyle" in text and not _FORMULA.search(text):
        text = "".join(_legacy_annotations(text))
    pos = 0
    for match in _FORMULA.finditer(text):
        if match.start() > pos:
            yield text[pos:match.start()]
        tex     = _SPACE.sub(" ", next(part for part in match.groups() if part)).strip()
        display = match[2] is not None or _aligned_rows(tex) is not None
        plain, rich = render_formula(tex, display)
        yield {"type": "math", "latex": tex, "display": display, "text": plain, "html": rich}
        pos = match.end()
        if re.match(r" -[a-z]", text[pos:pos + 3]):
            pos += 1
    if pos < len(text):
        yield text[pos:]


def math_html(text, format_text=html.escape):
    # A formula in a link label would otherwise split the wiki link across text runs.
    text = re.sub(r"\[\[([^\[\]|]*\\\([^\[\]|]*\\\)[^\[\]|]*)\|[^\[\]]+\]\]", r"\1", text)
    return "".join(format_text(part) if isinstance(part, str) else part["html"] for part in math_parts(text))


def math_json(text, format_text):
    nodes = []
    for part in math_parts(text):
        if isinstance(part, str):
            nodes.extend(format_text(part))
        else:
            part.pop("html")
            nodes.append(part)
    return nodes
