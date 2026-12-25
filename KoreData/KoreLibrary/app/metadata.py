"""Bibliographic fields shared by imports, API edits and portable catalogs."""
import html
import re
from collections import defaultdict
from datetime import date


FIELDS = {
    "original_title": "Original work title", "translator": "Translator",
    "illustrator": "Illustrator", "editor": "Editor", "original_language": "Original language",
    "original_date": "Original publication date", "edition_date": "Edition publication date",
    "gutenberg_release": "Gutenberg release date", "series": "Series", "volume": "Volume",
    "edition": "Edition", "identifier": "Edition identifier", "publisher": "Publisher",
    "subjects": "Subjects (one per line)",
}
LANGUAGES = {
    "english": "en", "french": "fr", "spanish": "es", "german": "de",
    "italian": "it", "portuguese": "pt", "latin": "la", "ancient greek": "grc",
    "greek": "el", "dutch": "nl", "russian": "ru", "chinese": "zh", "japanese": "ja",
}


def normalize_language(value):
    if not value or not value.strip():
        return None
    code = value.strip().lower().replace("_", "-")
    code = LANGUAGES.get(code, code)
    if not re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]{2,8}){0,4}", code):
        raise ValueError("Use a language code such as en, grc or pt-BR.")
    return code


def publication_year(text):
    match = re.fullmatch(
        r"(?:(?:c|ca|circa|approx)\.?\s*)?(-?\d{1,5})(-\d\d-\d\d)?\s*(BC[E]?|AD|CE)?\??", text, re.I)
    if not match or not int(match[1]):
        raise ValueError("Use a year, e.g. c. 380 BCE, or YYYY-MM-DD.")
    year = int(match[1])
    if match[2]:
        date.fromisoformat(f"{abs(year):04d}{match[2]}")
    return -abs(year) if (match[3] or "").upper().startswith("BC") else year


def validate_year(year):
    if year is not None and (not isinstance(year, int) or not year or abs(year) > 99999):
        raise ValueError("Enter a nonzero year between -99999 and 99999.")
    return year


def normalize_metadata(values):
    if values is None:
        return {}
    if not isinstance(values, dict):
        raise ValueError("Book metadata must be an object.")
    result = {}
    for key, value in values.items():
        if key not in FIELDS:
            raise ValueError(f"Unknown metadata field: {key}")
        if value is None or value == "":
            continue
        if key == "subjects":
            if not isinstance(value, list) or not all(isinstance(s, str) for s in value):
                raise ValueError("Subjects must be a list of strings.")
            value = list(dict.fromkeys(s.strip() for s in value if s.strip()))
        elif not isinstance(value, str):
            raise ValueError(f"Expected text for {FIELDS[key]}.")
        else:
            value = value.strip()
            if value and key in ("original_date", "edition_date", "gutenberg_release"):
                publication_year(value)
            if key == "original_language":
                value = normalize_language(value)
        if value:
            result[key] = value
    return result


def parse_metadata(soup):
    tags = defaultdict(list)
    for node in soup.select("meta[content]"):
        name = (node.get("name") or node.get("property") or "").lower()
        value = " ".join(html.unescape(node["content"]).split())
        if value:
            tags[name].append(value)

    def all_values(*keys):
        return list(dict.fromkeys(value for key in keys for value in tags[key]))

    def first(*keys):
        return next(iter(all_values(*keys)), None)

    subjects = all_values("dc.subject", "dcterms.subject", "subject")
    metadata = {
        "subjects": subjects,
        "translator": "; ".join(all_values("marcrel.trl", "translator", "dc.contributor.translator")),
        "illustrator": "; ".join(all_values("marcrel.ill", "illustrator", "dc.contributor.illustrator")),
        "editor": "; ".join(all_values("marcrel.edt", "editor", "dc.contributor.editor")),
        "original_title": first("original_title", "dc.title.original"),
        "series": first("series", "dcterms.ispartof"), "volume": first("volume", "citation_volume"),
        "publisher": first("dc.publisher", "publisher"), "edition": first("edition", "citation_edition"),
        "identifier": first("pg.id", "dc.identifier", "dcterms.identifier"),
        "original_language": first("original_language", "dc.language.original"),
        "original_date": first("original_date", "dc.date.original"),
        "edition_date": first("edition_date", "citation_publication_date", "citation_date", "date"),
        "gutenberg_release": first("pg.released", "pg.release_date", "dcterms.issued"),
    }
    gutenberg = first("pg.id", "pg.title", "pg.released") or any(
        "gutenberg" in value.lower() for value in all_values("dcterms.source", "dc.identifier", "dcterms.identifier", "generator")
    )
    created = first("dcterms.created")
    if gutenberg:
        # Ebookmaker's creation date belongs to the digital release, not the original work.
        metadata["gutenberg_release"] = metadata["gutenberg_release"] or created
        source = first("dcterms.source") or ""
        number = re.search(r"gutenberg\.org/(?:files|ebooks|cache/epub)/(\d+)", source, re.I)
        if number and not metadata["identifier"]:
            metadata["identifier"] = number[1]
    else:
        metadata["original_date"] = metadata["original_date"] or created
    key = "gutenberg_release" if gutenberg else "edition_date"
    metadata[key] = metadata[key] or first("dc.date")
    details = {}
    for key, value in metadata.items():
        if key in ("original_date", "edition_date", "gutenberg_release") and value:
            value = re.sub(r"^(\d{4}-\d\d-\d\d)T.*$", r"\1", value)
        try:
            details.update(normalize_metadata({key: value}))
        except ValueError:
            continue  # A malformed source date or language should not discard the entire book.
    language = None
    for value in all_values("dc.language", "dcterms.language", "language") + [soup.html and soup.html.get("lang")]:
        try:
            language = normalize_language(value)
            if language:
                break
        except ValueError:
            continue
    published = details.get("original_date") or details.get("edition_date")
    creators = all_values("dc.creator", "dcterms.creator", "marcrel.aut", "author", "citation_author")
    return {
        "title": first("dc.title", "dcterms.title", "pg.title", "title", "citation_title"),
        "author": "; ".join(creators) or None, "language": language,
        "genre": first("genre", "dc.type.genre") or next(iter(subjects), None),
        "year": publication_year(published) if published else None, "metadata": details,
    }
