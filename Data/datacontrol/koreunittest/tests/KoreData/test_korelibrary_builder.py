import json
import os
import shutil
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreData"
for path in (ROOT / "KoreLibrary", ROOT / "CommonCode"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app import builder, database as db
from app.server import app

PATH = "/ui/library/build"
OPTIONS = dict(catalog="local", host="http://kiwix", zim="gutenberg_en", language="en",
               author="Author, One", preserve_translations="true", review_anthologies="true")


@contextmanager
def isolated(fetch):
    root = Path.cwd() / (".build-test-" + uuid4().hex)
    root.mkdir()
    with patch.multiple(db, DATA_DIR=root, _DB_PATH=root / "library.db", _connections={},
                        _BUNDLED_CATALOGS_DIR=root / "bundled"), patch.object(httpx.Client, "get", fetch):
        try:
            db.init_db()
            yield TestClient(app)
        finally:
            for key in list(builder._active):
                wait(key)
            for conn in db._connections.values():
                conn.close()
            shutil.rmtree(root)


def wait(key):
    start = monotonic()
    while key in builder._active:
        assert monotonic() - start < 10
        sleep(.01)
    with closing(builder._store()) as conn:
        job = builder._load(conn, key)
    assert not job.get("error"), job
    return job


def post(client, data, key=None):
    response = client.post(f"{PATH}/{key}" if key else PATH, data=data, follow_redirects=False)
    assert response.status_code == 303, response.text
    return wait(response.headers["location"].split("=")[-1])


def test_index_approval_retry_and_cache():
    calls = []

    def fetch(self, url):
        calls.append(url)
        rows = [["Existing", "Author, One", "111", 1], ["Existing", "Author, One", "100", 2],
                ["Other", "Author, One Jr", "111", 3], ["PDF", "Author, One", "001", 4],
                ["Duplicate", "Author, One", "100", 5], ["French", "Author, One", "100", 6]]
        text = "<html lang='en-GB'><body>One beautiful summer day in the middle of May</body></html>"
        if url.endswith("authors.js"):
            text = 'var authors_json_data = [["Author, One", "37"]];'
        if url.endswith("auth_37_lang_en_by_popularity.js"):
            text = f"var json_data = {json.dumps(rows)};"
        if url.endswith(".6"):
            text = text.replace("en-GB", "fr")
        status = 503 if url.endswith(".5") and calls.count(url) == 1 else 200
        return httpx.Response(status, text=text, headers={"content-type": "text/html"}, request=httpx.Request("GET", url))

    with isolated(fetch) as client:
        db.add_book("Existing", "Other words", author="Author, One", source="kiwix",
                    source_id="http://kiwix/viewer#gutenberg_en/Existing.1")
        assert client.request("GET", PATH).is_success
        job = post(client, OPTIONS)
        key = job["id"]
        assert job["counts"] == {"present": 1, "missing": 2, "new edition": 1, "no HTML": 1}
        job = post(client, {"action": "analyse", "selected": [2, 5, 6]}, key)
        assert job["phase"] == "approval"
        assert "found fr" in job["items"][2]["error"]
        job = post(client, {"action": "retry", "selected": [5]}, key)
        assert [i["recommended"] for i in job["items"] if i["state"] == "ready"] == [True, False]
        assert len(db.list_books()) == 1
        assert "100% overlap" in client.request("GET", f"{PATH}?job={key}").text
        with patch.object(db, "add_imported_book", side_effect=ValueError("Unavailable")):
            report = post(client, {"action": "approve", "selected": [2, 6]}, key)
        assert report["items"][0]["state"] == "import error"
        job = post(client, {"action": "retry", "selected": [2]}, key)
        assert [i["state"] for i in job["items"]] == ["imported", "skipped", "skipped"]
        assert len(db.list_books()) == 2
        assert post(client, OPTIONS)["counts"]["present"] == 2
        assert len(calls) == 6


def test_interrupted_build_requires_resume_and_explicit_approval():
    def fetch(self, url):
        if url.endswith("authors.js"):
            return httpx.Response(404, request=httpx.Request("GET", url))
        return httpx.Response(200, text='var json_data = [["Example","Author, One","100",10]];',
                              request=httpx.Request("GET", url))

    with isolated(fetch) as client:
        assert client.post(PATH, data=dict(OPTIONS, catalog="absent")).status_code == 422
        with closing(builder._store()) as conn:
            builder._save(conn, dict(id="interrupted", phase="discovery", created="2026",
                                     options=builder.Options(**OPTIONS).model_dump(), items=[]))
        assert "Resume discovery" in client.request("GET", f"{PATH}?job=interrupted").text
        assert post(client, {"action": "resume"}, "interrupted")["phase"] == "choose"
        assert client.post(f"{PATH}/interrupted", data={"action": "approve", "selected": [10]}).status_code == 409
        assert not db.list_books()


def test_batch_review_stages_without_writing_and_reuses_source():
    def fetch(self, url):
        assert url == "http://kiwix/content/gutenberg_en/Verse.1"
        return httpx.Response(200, text='<html lang="en"><body>The new verse.</body></html>',
                              headers={"content-type": "text/html"}, request=httpx.Request("GET", url))

    with isolated(fetch) as client:
        url = "http://kiwix/viewer#gutenberg_en/Verse.1"
        result = client.post("/api/kiwix/import/review", json={"urls": [url, url]})
        assert result.status_code == 202
        key = result.json()["url"].split("=")[-1]
        job = wait(key)
        assert len(job["items"]) == 1 and job["phase"] == "approval" and not db.list_books()
        assert job["items"][0]["state"] == "ready", job["items"]
        post(client, {"action": "approve", "selected": [1]}, key)
        assert db.get_book(1)["title"] == "Verse"
        assert builder.source_defaults("local") == ("http://kiwix", "gutenberg_en")
