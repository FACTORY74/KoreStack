import unittest

from bs4 import BeautifulSoup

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


class MediaWikiToHtmlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        template = next(item for item in DEFAULT_TEMPLATES if item["name"] == "MediaWiki to HTML")
        cls.code = template["node"]["code"]

    def convert(self, content):
        return _execute_node(
            {"kind": "python", "code": self.code},
            {"content": content},
            timeout=10,
        )

    def test_email_tables_preserve_structure_and_escape_content(self):
        result = self.convert(
            "# Table check\n\nBefore.\n\n"
            "<<<TABLE>>><table class='wikitable' onclick='bad()'>"
            "<caption>Results &amp; totals</caption>"
            "<tr><th rowspan='2'>Year</th><th colspan=2>[[Platforms|Platforms &amp; tools]]</th></tr>"
            "<tr><th>'''Primary'''</th><th>Secondary</th></tr>"
            "<tr><td>2026</td><td>&lt;script&gt;bad()&lt;/script&gt;</td><td>&nbsp;</td></tr>"
            "</table><<<ENDTABLE>>>\n\n"
            "<<<TABLE>>><table><caption></caption><tr><td>Another table</td></tr></table><<<ENDTABLE>>>\n\nAfter."
        )

        self.assertTrue(result["ok"], result.get("error"))
        rendered = result["outputs"]["html"]
        soup = BeautifulSoup(rendered, "html.parser")
        tables = soup.find_all("table")
        self.assertEqual(len(tables), 2)
        self.assertEqual(len(tables[0].find_all("tr")), 3)
        self.assertEqual(tables[0].find("th")["rowspan"], "2")
        self.assertEqual(tables[0].find_all("th")[1]["colspan"], "2")
        self.assertEqual(tables[0].caption.get_text(), "Results & totals")
        self.assertIsNone(tables[1].caption)
        self.assertEqual(tables[0].find_all("th")[1].get_text(), "Platforms & tools")
        self.assertEqual(tables[0].find("strong").get_text(), "Primary")
        self.assertEqual(tables[0].find_all("td")[1].get_text(), "<script>bad()</script>")
        self.assertEqual([element.name for element in soup.children], [
            "h1", None, "p", None, "table", None, "table", None, "p",
        ])
        self.assertIn("border-collapse:collapse", tables[0]["style"])
        self.assertIn("padding:6px 8px", tables[0].find("td")["style"])
        self.assertIsNone(soup.find("script"))
        self.assertNotIn("onclick", rendered)
        self.assertNotIn("<<<TABLE>>>", rendered)
        self.assertNotIn("&lt;table", rendered)

    def test_existing_headings_lists_and_compact_references_are_preserved(self):
        result = self.convert(
            "# Article title\n\n== Section ==\n\n"
            "A [[Target|label & more]] with '''bold''' and ''italic''.\n\n"
            "* One\n* Two\n\n== References ==\n# ^ First citation\n# Second citation"
        )
        self.assertTrue(result["ok"], result.get("error"))
        soup = BeautifulSoup(result["outputs"]["html"], "html.parser")
        self.assertEqual(soup.h1.get_text(), "Article title")
        self.assertEqual(soup.h2.get_text(), "Section")
        self.assertIn("label & more", soup.p.get_text())
        self.assertEqual(soup.strong.get_text(), "bold")
        self.assertEqual(soup.em.get_text(), "italic")
        self.assertEqual([item.get_text() for item in soup.ul.find_all("li")], ["One", "Two"])
        self.assertEqual([item.get_text() for item in soup.ol.find_all("li")],
                         ["First citation", "Second citation"])
        self.assertIn("font-size:12px", soup.h4["style"])
        self.assertIn("font-size:12px", soup.ol["style"])

    def test_malformed_tables_fail_instead_of_producing_a_broken_email(self):
        for content, error in [
            ("<<<TABLE>>><table><tr><td>Unfinished</td></tr></table>",
             "Unmatched MediaWiki table marker"),
            ("<<<TABLE>>><table></table><<<ENDTABLE>>>",
             "A marked MediaWiki table contained no rows"),
        ]:
            with self.subTest(content=content):
                result = self.convert(content)
                self.assertFalse(result["ok"])
                self.assertIn(error, result["error"])


if __name__ == "__main__":
    unittest.main()
