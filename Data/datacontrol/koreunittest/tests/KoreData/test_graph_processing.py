"""KoreGraph native book import and processing descriptor regression checks."""
import io
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

DATA = Path(os.environ["KORESTACK_ROOT"]) / "KoreData"
sys.path[:0] = [str(DATA / "KoreGraph"), str(DATA / "CommonCode")]

from app import server


class GraphProcessingTests(unittest.TestCase):
    def test_discovery_continues_past_invalid_descriptor(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "bad.json").write_text("{", encoding="utf-8")
            (folder / "good.json").write_text('{"script":"sample.py"}', encoding="utf-8-sig")
            (folder / "sample.py").touch()
            with patch.object(server, "_get_scripts_dir", return_value=folder), self.assertLogs(level="ERROR"):
                found = server._list_processing_scripts()
            self.assertEqual([script["id"] for script in found], ["good"])

    def test_import_uses_configured_library_and_decodes_chunk(self):
        with (
            patch.object(server, "get_suite_urls_map", return_value={"korelibrary": "http://library"}),
            patch.object(server.urllib.request, "urlopen",
                         return_value=io.BytesIO(b'{"chunk":"Mary wrote books.","has_more":false}')) as fetch,
            patch.object(server, "graph_connection_create_many", return_value={"accepted": 1, "errors": []}) as save,
        ):
            result = server.graph_connection_import_library_book("book")
        self.assertTrue(fetch.call_args.args[0].startswith("http://library/books/book/chunk?"))
        self.assertEqual(result["submitted"], 1)
        save.assert_called_once_with([{"start": "Mary", "connection": "wrote", "end": "books"}])
