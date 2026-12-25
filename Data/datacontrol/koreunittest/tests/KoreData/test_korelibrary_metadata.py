import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreData"
for path in (ROOT / "KoreLibrary", ROOT / "CommonCode"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app import database as db
from app.endpoint_api import _parse_gutenberg_html
from app.server import app


SOURCE = """<html lang="en"><head>
<meta name="dc.creator" content="A &amp;amp; B">
<meta name="dc.creator" content="Second, Author">
<meta name="marcrel.trl" content="Jowett">
<meta name="dc.language" content="French">
<meta name="dc.subject" content="Ethics">
<meta name="dc.subject" content="Politics">
<meta name="PG.Id" content="1497">
<meta name="dc.date" content="2013-01-01">
</head><body>New source text</body></html>"""


def test_gutenberg_creators_and_release_are_separate():
    book = _parse_gutenberg_html(SOURCE)
    assert book["language"] == "fr"
    assert book["author"] == "A & B; Second, Author"
    assert book["metadata"]["translator"] == "Jowett"
    assert book["metadata"]["subjects"] == ["Ethics", "Politics"]
    assert book["metadata"]["gutenberg_release"] == "2013-01-01"
    assert book["year"] is None
    kiwix = _parse_gutenberg_html('''<meta name="dcterms.source" content="https://www.gutenberg.org/files/1497/1497-h/1497-h.htm">
        <meta name="dcterms.created" content="1998-10-01"><body>The Republic</body>''')
    assert kiwix["year"] is None
    assert kiwix["metadata"] == {"identifier": "1497", "gutenberg_release": "1998-10-01"}


def test_metadata_refresh_edit_and_legacy_portability():
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder).resolve()
        bundled = root / "bundled"
        bundled.mkdir()
        with closing(sqlite3.connect(bundled / "old.db")) as legacy, legacy:
            db._migrate_legacy_schema(legacy)
            legacy.execute("PRAGMA user_version=1")
            legacy.execute("INSERT INTO books(title,source,source_id) VALUES('Old','gutenberg','1497')")
        (root / "library.db").write_bytes((bundled / "old.db").read_bytes())
        with patch.multiple(db, DATA_DIR=root, _DB_PATH=root / "library.db",
                            _BUNDLED_CATALOGS_DIR=bundled, _connections={}):
            try:
                db.init_db()
                client = TestClient(app)
                assert db.get_book("old:1")["metadata"] == {}
                url = "http://localhost/viewer#gutenberg_en/Republic.1497"
                data = dict(title="Republic", source="kiwix", source_id=url, body="Keep")
                assert client.post("/api/books", json=data).status_code == 409
                data.update(catalog="new", metadata={"original_date": "c. 380 BCE"})
                assert client.post("/api/books", json=data).json()["year"] == -380
                api = "/api/books/new:1"
                assert client.patch(api, json={"language": "not a language"}).status_code == 400
                response = httpx.Response(200, text=SOURCE, request=httpx.Request("GET", url))
                with patch.object(httpx.AsyncClient, "get", return_value=response):
                    endpoint = api + "/refresh-metadata"
                    assert client.post(endpoint).json()["changes"]["metadata"]["translator"] == "Jowett"
                    assert not db.get_book("new:1")["author"]
                    assert client.post(endpoint + "?apply=true").json()["applied"]
                ui = "/ui/library/new:1/edit"
                assert "Jowett" in client.get(ui).text
                assert client.post(ui, data={"title": "Republic", "translator": "Cary"},
                                   follow_redirects=False).status_code == 303
                book = db.get_book("new:1")
                assert book["metadata"]["translator"] == "Cary"
                assert book["metadata"]["original_date"] == "c. 380 BCE"
                assert book["body"] == "Keep"
                content = client.get("/api/catalogs/new/export").content
                assert client.post("/api/catalogs", data={"label": "Copy"},
                                   files={"file": ("copy.db", content)}).is_success
                assert db.get_book("copy:1")["metadata"] == book["metadata"]
            finally:
                for conn in db._connections.values():
                    conn.close()
