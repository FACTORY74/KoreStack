import unittest

from KoreAgentNetwork.app.runtime import _execute_node
from KoreAgentNetwork.app.templates import DEFAULT_TEMPLATES


class MediaWikiToJsonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        template = next(item for item in DEFAULT_TEMPLATES if item["name"] == "MediaWikiToJSON")
        cls.code = template["node"]["code"]

    def convert(self, content):
        return _execute_node(
            {"kind": "python", "code": self.code},
            {"content": content},
            timeout=10,
        )

    def test_table_markers_produce_structured_table_block(self):
        result = self.convert(
            "== Games ==\n\n"
            "<<<TABLE>>><table><tr>"
            '<th rowspan="2">Year</th><th colspan="2">Platforms</th></tr>'
            "<tr><th>[[PS3|PlayStation 3]]</th><th>Switch</th></tr>"
            "<tr><td>2024</td><td>Yes<br>Maybe</td><td>&nbsp;</td></tr>"
            "</table><<<ENDTABLE>>>\n\nAfter the table."
        )

        self.assertTrue(result["ok"], result.get("error"))
        blocks = result["outputs"]["document"]["blocks"]
        table = next(block for block in blocks if block["type"] == "table")
        self.assertEqual([block["type"] for block in blocks], ["heading", "table", "paragraph"])
        self.assertEqual(table["rows"][0][0]["rowspan"], 2)
        self.assertEqual(table["rows"][0][1]["colspan"], 2)
        self.assertEqual(
            table["rows"][1][0]["content"],
            [{"type": "link", "target": "PS3", "text": "PlayStation 3"}],
        )
        self.assertEqual(table["rows"][2][1]["content"], [{"type": "text", "text": "Yes Maybe"}])
        self.assertNotIn("<<<TABLE>>>", str(table))

    def test_unmatched_table_marker_fails_explicitly(self):
        result = self.convert("<<<TABLE>>><table><tr><td>unfinished</td></tr></table>")

        self.assertFalse(result["ok"])
        self.assertIn("Unmatched MediaWiki table marker", result["error"])


if __name__ == "__main__":
    unittest.main()
