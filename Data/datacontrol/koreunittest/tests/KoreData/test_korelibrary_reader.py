import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreData"
for path in (ROOT / "KoreLibrary", ROOT / "CommonCode"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app import database as db
from app.server import app


def test_reader_upgrade_removes_tracking_but_keeps_explicit_marks():
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder).resolve()
        with patch.multiple(db, DATA_DIR=root, _DB_PATH=root / "library.db",
                            _BUNDLED_CATALOGS_DIR=root / "bundled", _connections={}):
            try:
                db.init_db()
                check_reader(TestClient(app))
            finally:
                for conn in db._connections.values():
                    conn.close()


def check_reader(client):
    db.add_book("Voyage", "## Start\n\nFirst\n\n## End\n\nLast words")
    db.add_book("Other", "Words")
    with closing(sqlite3.connect(db.DATA_DIR / "reading.sqlite3")) as conn, conn:
        conn.execute("""CREATE TABLE locations(id INTEGER PRIMARY KEY AUTOINCREMENT, book TEXT NOT NULL,
                        label TEXT, block INTEGER NOT NULL, fraction REAL NOT NULL, percent REAL, reading_status TEXT)""")
        conn.execute("CREATE UNIQUE INDEX progress ON locations(book) WHERE label IS NULL")
        conn.execute("INSERT INTO locations VALUES (1,'local:1','Old bookmark',1,0.2,20,NULL)")
        conn.execute("INSERT INTO locations VALUES (2,'local:1',NULL,3,0.5,60,'Reading')")
    db.init_db()
    with db.reading_db() as (conn, _):
        assert conn.execute("SELECT count(*) FROM locations").fetchone()[0] == 1
        assert not {"percent", "reading_status"}.intersection(row[1] for row in conn.execute("PRAGMA table_info(locations)"))
    url = "/api/reading/local:1"
    assert client.get(url).json()["bookmarks"][0]["label"] == "Old bookmark"
    position = dict(block=3, fraction=0.2, quote="Last words", text_offset=16)
    assert client.put(url, json=position).status_code == 405
    assert set(client.get(url).json()) == {"bookmarks", "annotations"}
    page = client.get("/ui/library?limit=1&offset=1").text
    assert "Continue Reading" not in page and "Unread" not in page and "<th>Progress" not in page
    assert "Last words" in client.get("/ui/library/local:1?passage=Last%20words").text
    data = dict(**position, label="End", note="<b>my note</b>")
    assert client.post(url + "/annotations", json={**data, "quote": " "}).status_code == 422
    annotation = client.post(url + "/annotations", json=data).json()
    assert client.get(url).json()["annotations"] == [annotation]
    assert annotation["note"] == data["note"] and annotation["text_offset"] == 16
    saved = client.get("/ui/library/saved").text
    assert "Old bookmark" in saved and "&lt;b&gt;my note" in saved
    assert f"local:1?mark={annotation['id']}" in saved
    assert "Old bookmark" not in client.get("/ui/library/saved?catalog=other").text
    assert client.delete(f"{url}/bookmarks/{annotation['id']}").status_code == 404
    assert client.delete(f"{url}/annotations/{annotation['id']}").status_code == 204
    reader = client.get("/ui/library/local:1").text
    assert "reading-state" not in reader and "savePosition" not in reader and "time-left" not in reader
    db.update_book_body(2, '[One](#one)\n\n<span id="one"></span>\n\n## First\n\nOpening only.\n\n'
                          '```\n## <span id="fake"></span>Sample\n```\n\n'
                          '## <span id="two"></span>Second\n\nLast only.\n\n[Back](#one)')
    book = "/ui/library/local:2"
    last = client.get(book + "?chapter=3").raise_for_status().text
    assert "Last only." in last and "Opening only." not in last
    assert 'href="?chapter=2#one"' in last
    assert client.get(book + "?chapter=4").status_code == 404
    assert 'href="#one"' in client.get(book).text
