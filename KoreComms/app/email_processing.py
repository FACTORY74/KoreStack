from __future__ import annotations

import re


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


def extract_latest_reply(content: str) -> str:
    """Remove quoted prior email content, retaining the newest reply text."""
    lines = str(content or "").splitlines()
    for index, line in enumerate(lines):
        if (
            line.lstrip().startswith(">")
            or _ON_WROTE_RE.match(line)
            or _ORIGINAL_MESSAGE_RE.match(line)
            or re.match(r"^\s*Begin forwarded message:\s*$", line, re.IGNORECASE)
            or _is_outlook_quote_header(lines, index)
        ):
            return "\n".join(lines[:index]).strip()
    return "\n".join(lines).strip()
