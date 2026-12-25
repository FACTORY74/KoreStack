import os
import sys
import zlib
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
from app.server import app


def isolated_library(test):
    def run():
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.multiple(db, DATA_DIR=root, _DB_PATH=root / "library.db",
                                _BUNDLED_CATALOGS_DIR=root / "bundled", _connections={}):
                try:
                    db.init_db()
                    test(TestClient(app))
                finally:
                    for conn in db._connections.values():
                        conn.close()
    run.__name__ = test.__name__
    return run


@isolated_library
def test_status_word_totals_follow_catalog_selection(client):
    client.post("/api/catalogs", data={"label": "Verse"}).raise_for_status()
    assert client.get("/status?catalog=verse").json()["total_words"] == 0
    db.add_book("One", "Two words")
    db.add_book("Two", "Three more words", catalog="verse")
    status = client.get("/status").json()
    assert status["total_words"] == 5
    assert {c["id"]: c["total_words"] for c in status["catalogs"]} == {"local": 2, "verse": 3}
    assert client.get("/status?catalog=verse").json()["total_words"] == 3


@isolated_library
def test_round_trip_keeps_details_book_ids_and_search(client):
    response = client.post("/api/catalogs", data={"label": "Historic Works"})
    assert response.json() == {"id": "historic-works"}
    book = db.add_book("Example", "Longships", author="Anon", genre="Epic", catalog="historic-works")
    assert client.patch("/api/catalogs/historic-works", data={
        "label": "Old Epics", "description": "Verse and prose",
    }).is_success
    page = client.get("/ui/library/collections?catalog=historic-works")
    assert "Old Epics" in page.text and "Verse and prose" in page.text
    exported = client.get("/api/catalogs/historic-works/export")
    assert exported.is_success
    imported = client.post("/api/catalogs", files={"file": ("archive.db", exported.content)})
    assert imported.json() == {"id": "old-epics"}
    assert db.get_book(book["id"], catalog="old-epics")["body"] == "Longships"
    assert db.search_books(q="longships", catalog="old-epics")[0]["genre"] == "Epic"
    assert next(c for c in db.list_catalogs() if c["id"] == "old-epics")["description"] == "Verse and prose"
    assert client.post("/api/catalogs", files={"file": ("archive.db", exported.content)}).status_code == 409


@isolated_library
def test_transfer_rolls_back_conflict_and_maintains_both_indexes(client):
    db.add_book("North", "Longships", notes="preserve")
    db.add_book("South", "Desert")
    for label in ("A", "B"):
        assert client.post("/api/catalogs", data={"label": label}).is_success
    url = "/api/catalogs/local/transfer"
    assert client.post(url, json={"action": "copy", "destination": "a", "ids": [2]}).is_success
    move = {"action": "move", "destination": "a", "ids": [1, 2]}
    assert client.post(url, json=move).status_code == 409
    assert len(db.list_books(catalog="a")) == 1
    assert len(db.list_books(catalog="local")) == 2
    assert db.search_books(q="longships", catalog="local")
    result = client.post(url, json={**move, "destination": "b"})
    assert result.json()["count"] == 2
    assert not db.list_books(catalog="local")
    assert not db.search_books(q="longships", catalog="local")
    assert db.search_books(q="longships", catalog="b")[0]["notes"] == "preserve"
    assert db.get_book("b:2")["body"] == "Desert"


@isolated_library
def test_invalid_upload_and_reserved_names_never_replace_local(client):
    db.add_book("Existing", "Preserved")
    for label in ("library", "LOCAL", "NUL", "  "):
        assert client.post("/api/catalogs", data={"label": label}).status_code in (400, 409)
    assert client.post("/api/catalogs", files={"file": ("wrong.db", b"invalid")}).status_code == 400
    assert [cat["id"] for cat in db.list_catalogs()] == ["local"]
    assert db.get_book(1)["title"] == "Existing"


@isolated_library
def test_bundled_database_is_copy_only(client):
    db.add_book("Existing", "Preserved")
    db._BUNDLED_CATALOGS_DIR.mkdir()
    export = client.get("/api/catalogs/local/export")
    (db._BUNDLED_CATALOGS_DIR / "sample.db").write_bytes(export.content)
    assert client.post("/api/catalogs", data={"label": "Books"}).is_success
    url = "/api/catalogs/sample/transfer"
    request = {"action": "move", "destination": "books", "ids": [1]}
    assert client.post(url, json=request).status_code == 400
    assert client.post(url, json={**request, "action": "copy"}).is_success
    assert db.get_book("books:1")["body"] == db.get_book("sample:1")["body"]


@isolated_library
def test_kiwix_imports_check_edition_and_destination_not_title(client):
    assert client.post("/api/catalogs", data={"label": "Poems"}).is_success
    host = "http://localhost:8080"
    base = "/api/kiwix/import"
    source = "gutenberg_en/Verse.12"
    viewer = host + "/viewer#" + source

    async def fetch(url):
        text = "<p>Short verse.</p>" if "empty" not in url else ""
        return httpx.Response(200, text="<title>Verse</title><body>" + text + "</body>",
                              request=httpx.Request("GET", url))

    with patch.object(httpx.AsyncClient, "get", side_effect=fetch):
        data = dict(kiwix_url=host, zim_name="gutenberg_en", title="Verse", catalog="poems",
                    article_url="/content/" + source)
        imported = client.post(base, json=data)
        assert imported.json()["route_id"] == "poems:1"
        assert client.post(base + "/viewer", json={"viewer_url": viewer, "catalog": "poems"}).status_code == 409
        assert client.post(base + "/viewer", json={"viewer_url": viewer}).json()["route_id"] == "local:1"
        result = client.post(base + "/viewer/batch", json={
            "catalog": "poems", "urls": [viewer, viewer + "3", viewer.replace("Verse", "Verse_cover"),
                                         viewer.replace("Verse", "empty")],
        }).json()
        assert result["summary"] == {"ok": 1, "exists": 1, "error": 2}
        assert result["results"][1]["id"] == "poems:2"
        assert len(db.list_books(catalog="poems")) == 2
        assert len(db.list_books(catalog="local")) == 1


@isolated_library
def test_health_scan_and_clear_metadata_do_not_change_text(client):
    body = "## Contents\n\n[Missing](#lost)\n\n## Start\n\nFirst paragraph."
    db.add_book("First", body, year=1912, genre="Epic", author="Author", notes="Notes", language="en")
    db.add_book("Copy", body)
    response = client.post("/ui/library/local:1/edit", data={
        "title": "First", "year": "", "genre": "", "author": "", "notes": "",
    }, follow_redirects=False)
    assert response.status_code == 303
    book = db.get_book(1)
    assert all(book[key] is None for key in ("author", "genre", "year", "notes"))
    assert book["language"] == "en" and book["body"] == body
    report = client.get("/ui/library/collections?health=true").text
    for message in ("Broken links (1): lost", "Possible duplicate", "Missing author, year, genre", "Short work"):
        assert message in report
    assert db.get_book(1) == book
    page = client.get("/ui/library/local:1").text
    assert "cdn.jsdelivr" not in page and '<a href="#lost">Missing</a>' in page


@isolated_library
def test_quality_review_reuses_unchanged_books_and_surfaces_overlaps(client):
    from app import quality

    text = " ".join(f"chapter {n} tells a different story" for n in range(300))
    db.add_book("Novel", text)
    db.add_book("Novel, Volume 1", text[:text.index("chapter 120")])
    db.add_book("Illustrated edition", "# Preface\n\n" + text.upper())
    url = "/api/catalogs/local/quality"
    report = client.get(url).raise_for_status().json()
    pairs = {tuple(pair["ids"]): pair for pair in report["pairs"]}
    assert pairs[1, 2]["kind"] == "partial" and pairs[1, 2]["keeper"] == 0
    assert pairs[1, 3]["kind"] == "edition"
    assert "fingerprint" not in report["books"][0]
    with patch.object(quality, "assess", wraps=quality.assess) as score:
        assert client.get(url).json() == report
        assert score.call_count == 0
        db.update_book_body(2, "Unrelated text.")
        after = client.get(url).raise_for_status().json()
        assert score.call_count == 1
        assert [p["ids"] for p in after["pairs"]] == [[1, 3]]
    assert len(db.list_books()) == 3


def test_translation_and_cover_are_not_preferred_as_clean_editions():
    from app.quality import assess, compare

    original = assess(dict(title="Republic", body="An original translation.", metadata={"translator": "A"}))
    other = assess(dict(title="Republic", body="Translated by another person.", metadata={"translator": "B"}))
    assert compare(original, other)["kind"] == "translation"
    cover = assess(dict(title="Republic (cover)", body="Cover details"))
    assert cover["errors"] and cover["score"] == 0


@isolated_library
def test_shared_bookmarks_follow_moves_not_copies(client):
    db.add_book("One", "Some words.")
    db.add_book("Two", "Other words.")
    client.post("/api/catalogs", data={"label": "Fiction"}).raise_for_status()
    url = "/api/reading/local:1"
    position = {"block": 7, "fraction": 0.3}
    mark = client.post(url + "/bookmarks", json={**position, "label": "Return here"}).json()
    second = TestClient(app)
    assert second.get(url).json()["bookmarks"] == [mark]
    assert second.delete(f"/api/reading/local:2/bookmarks/{mark['id']}").status_code == 404
    client.post("/api/catalogs/local/transfer", json={
        "action": "move", "ids": [1], "destination": "fiction",
    }).raise_for_status()
    assert client.get(url).status_code == 404
    assert second.get("/api/reading/fiction:1").json()["bookmarks"] == [mark]
    new = db.move_book("fiction:1", "local")
    url = "/api/reading/" + new["route_id"]
    assert second.delete(f"{url}/bookmarks/{mark['id']}").status_code == 204
    assert client.get(url).json()["bookmarks"] == []


@isolated_library
def test_search_inflates_only_visible_snippet_blocks(client):
    for i in range(3):
        db.add_book(f"Harbour {i}", "Starboard " + "line " * 100000)
    with patch.object(db, "_body_blocks", wraps=db._body_blocks) as blocks:
        assert db.search_books("harbour", fts_scope="metadata")[0]["snippet"] is None
        blocks.assert_not_called()
        assert "[Starboard]" in db.search_books("starboard", offset=1, limit=1)[0]["snippet"]
        assert blocks.call_count == 1
    data = zlib.compress(("a" * 32766 + "starboard" + "b" * 50000).encode())
    assert "[starboard]" in db._make_body_snippet(data, "starboard")
    assert "[starboard]" in db._make_body_snippet(zlib.compress(b"starboard " + b"a" * 100000)[:-4], "starboard")


@isolated_library
def test_global_search_page_and_saved_facets(client):
    db.add_book("Sea", "Harbour at dusk", year=1700)
    for label in ("Verse", "Other"):
        client.post("/api/catalogs", data={"label": label}).raise_for_status()
    db.add_book("Harbour", "Harbour", catalog="other")
    db.add_book("Harbour", "A poem", year=1701, catalog="verse", author="A", genre="Poetry",
                metadata={"subjects": ["Ports"]})
    query = "q=Harbour&catalogs=local&catalogs=verse&limit=1"
    assert client.get("/api/search?" + query).json()[0]["route_id"] == "verse:1"
    assert client.get("/api/search?" + query + "&offset=1").json()[0]["route_id"] == "local:1"
    assert client.get("/api/browse?catalogs=local,verse").json()["century"] == {"17": 1, "18": 1}
    assert client.get("/api/search?subject=Ports&century=18").json()[0]["author"] == "A"
    saved = "/api/saved-searches"
    client.post(saved, json={"name": "Ports", "query": query}).raise_for_status()
    item, = TestClient(app).get(saved).json()
    page = client.get("/ui/library/search?" + item["query"])
    assert "verse:1" in page.text and "other:1" not in page.text
    assert "catalogs=local&amp;catalogs=verse" in page.text
    assert client.delete(saved + "/" + str(item["id"])).status_code == 204
    assert not client.get(saved).json()


@isolated_library
def test_passage_links_and_agent_quotes_round_trip(client):
    body = "## A & B\n\n" + "wave " * 9000 + "harbour.\n\n## C\n\n" + "shore " * 50 + "harbour!"
    db.add_book("Guide", body)
    hits = client.get("/api/passages?book_id=local:1&q=harbour").json()
    assert [hit["chapter"] for hit in hits] == ["A & B", "C"]
    first = client.get("/api/search?q=harbour").json()[0]
    assert first["quote"] == hits[0]["quote"]
    assert "A+%26+B" in first["chapter_url"]
    assert "Jump to passage" in client.get("/ui/library/search?q=harbour").text
    assert client.get(first["passage_url"]).is_success
    agent = client.post("/api/skills/korelibrary_search/invoke", json={
        "arguments": {"q": "harbour", "book_id": "local:1"},
    }).json()["result"]
    assert len(agent) == len(hits)
    for hit in agent:
        response = client.get("/api/books/local:1/chunk", params={
            "offset": hit["offset_chars"], "length": hit["length_chars"],
        })
        assert response.json()["chunk"] == hit["quote"]
        assert hit["passage_url"].startswith("http://") and "?passage=" in hit["passage_url"]


@isolated_library
def test_passage_ignores_link_targets_and_preserves_accents(client):
    db.add_book("Trip", "[Contents](#cafe)\n\nCafeteria\n\nThe **Café** is open.")
    hit, = client.get("/api/search?q=cafe").json()
    assert "[Café]" in hit["snippet"]
    assert hit["passage_url"].endswith("passage=Caf%C3%A9")
