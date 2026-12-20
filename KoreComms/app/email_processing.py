from __future__ import annotations

import re
from email.message import EmailMessage

from bs4 import BeautifulSoup


_HTML_TAG_RE = re.compile(r"</?(?:article|blockquote|body|br|div|h[1-6]|html|li|ol|p|table|td|th|tr|ul)\b", re.I)


def email_content_type(content: str) -> str:
    return "text/html" if _HTML_TAG_RE.search(content) else "text/plain"


def outgoing_message(data: dict) -> EmailMessage:
    message = EmailMessage()
    message["To"]      = data["recipient"]
    message["Subject"] = data["subject"]
    if data["content_type"] == "text/html":
        message.set_content(html_email_text(data["content"], mark_quotes=False))
        message.add_alternative(data["content"], subtype="html")
    else:
        message.set_content(data["content"])
    return message


_REPLY_SUBJECT_PREFIX_RE = re.compile(r"^\s*re(?:\[\d+\])?\s*:\s*", re.IGNORECASE)
_ON_WROTE_RE = re.compile(r"^\s*On\s+.+\bwrote:\s*$", re.IGNORECASE)
_ORIGINAL_MESSAGE_RE = re.compile(
    r"^\s*[-_]{2,}\s*(?:Original Message|Forwarded message)\s*[-_]{2,}\s*$",
    re.IGNORECASE,
)


def normalise_email_subject(subject: str) -> str:
    """Return a case-insensitive subject key without reply prefixes."""
    value = " ".join(str(subject or "").split())
    while True:
        without_prefix = _REPLY_SUBJECT_PREFIX_RE.sub("", value, count=1)
        if without_prefix == value:
            return value.casefold()
        value = without_prefix


def is_reply_subject(subject: str) -> bool:
    return bool(_REPLY_SUBJECT_PREFIX_RE.match(str(subject or "")))


def _is_outlook_quote_header(lines: list[str], index: int) -> bool:
    if not re.match(r"^\s*From:\s*\S", lines[index], re.IGNORECASE):
        return False
    header_names = {
        match.group(1).casefold()
        for line in lines[index + 1:index + 6]
        if (match := re.match(r"^\s*(Sent|Date|To|Cc|Subject):", line, re.IGNORECASE))
    }
    return len(header_names.intersection({"sent", "date", "to", "cc", "subject"})) >= 2


def html_email_text(content: str, *, mark_quotes: bool = True) -> str:
    soup = BeautifulSoup(content, "html.parser")
    if mark_quotes:
        for quote in soup.select("blockquote, .gmail_quote, .yahoo_quoted"):
            if quote.parent:
                if quote.name != "blockquote" and quote.find("blockquote"):
                    continue
                quote.replace_with("\n> quoted email\n")
    for formula in soup.select('span[role="math"][aria-label]'):
        if formula.parent:
            formula.replace_with(formula["aria-label"])
    for element in soup.select("br, div, p, li, tr, h1, h2, h3, h4, h5, h6"):
        element.insert_before("\n")
        element.insert_after("\n")
    return soup.get_text().strip()


def reply_headers(parent: dict) -> tuple[str, str]:
    headers = parent["headers"]
    message_id = str(headers.get("message_id") or "").strip()
    references = re.findall(r"<[^<>\r\n]+>", headers.get("references") or headers.get("in_reply_to") or "")
    if message_id:
        references.append(message_id)
    return message_id, " ".join(dict.fromkeys(references))


def extract_latest_reply(content: str) -> str:
    """Remove quoted prior email content, retaining the newest reply text."""
    lines = str(content or "").splitlines()
    kept = []
    for index, line in enumerate(lines):
        if line.lstrip().startswith(">"):
            continue
        if _ON_WROTE_RE.match(line):
            following = next((s.lstrip() for s in lines[index + 1:] if s.strip()), "")
            if following.startswith(">"):
                continue
            break
        if (
            _ORIGINAL_MESSAGE_RE.match(line)
            or re.match(r"^\s*Begin forwarded message:\s*$", line, re.IGNORECASE)
            or _is_outlook_quote_header(lines, index)
        ):
            break
        kept.append(line)
    return "\n".join(kept).strip()
