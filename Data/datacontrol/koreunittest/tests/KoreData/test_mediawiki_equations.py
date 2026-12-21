"""MediaWiki import through isolated network blocks to a local MIME message."""
import os
import sys
import unittest
from email import policy
from email.parser import BytesParser
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(os.environ["KORESTACK_ROOT"])
sys.path[:0] = [str(ROOT / "KoreData" / name) for name in ("KoreReference", "CommonCode")]
from app.importers.kiwix import parse_kiwix_article
from KoreAgentNetwork.app.runtime import _execute_node
from KoreAgentNetwork.app.templates import DEFAULT_TEMPLATES
from KoreComms.app.email_processing import outgoing_message
from KoreCommon.math_text import math_html


class EquationTests(unittest.TestCase):
    def convert(self, name, body):
        node = next(item["node"] for item in DEFAULT_TEMPLATES if item["name"] == name)
        result = _execute_node(node, {"content": body}, timeout=10)
        self.assertTrue(result["ok"], result.get("error"))
        return result["outputs"]

    def test_sphere_import_through_email_and_json(self):
        page = r"""
            <p>Area = 4πr<sup>2</sup><sup class="reference">[1]</sup>.</p>
            <dl><dd><math data-mw='{"body":{"extsrc":"V_S=\\frac{4}{3}\\pi r^3"}}'>
                <mi>V</mi></math></dd></dl>
            <p>Root <span class="mwe-math-element"><math><semantics>
                <mi>duplicate</mi><annotation encoding="application/x-tex">{\displaystyle \sqrt{x}}</annotation>
                </semantics></math><img alt="duplicate"></span></p>
            <table><tr><td><math><msup><mi>x</mi><mn>2</mn></msup></math></td></tr></table>
        """
        body = parse_kiwix_article(page, "Sphere")["body"]
        self.assertIn("4πr².", body)
        self.assertNotIn("[1]", body)
        self.assertNotIn("duplicate", body)
        blocks = self.convert("MediaWikiToJSON", body)["document"]["blocks"]
        equation = blocks[1]["content"][0]
        self.assertEqual(equation["type"], "math")
        self.assertTrue(equation["display"])
        self.assertEqual(equation["latex"], r"V_S=\frac{4}{3}\pi r^3")
        self.assertEqual(blocks[-1]["rows"][0][0]["content"][0]["text"], "x^2")

        rendered = self.convert("MediaWiki to HTML", body)["html"]
        message = outgoing_message(dict(recipient="local@example.test", subject="Sphere",
                                        content_type="text/html", content=rendered))
        mail  = BytesParser(policy=policy.default).parsebytes(message.as_bytes())
        plain = mail.get_body(preferencelist=("plain",)).get_content()
        rich  = mail.get_body(preferencelist=("html",)).get_content()
        soup  = BeautifulSoup(rich, "html.parser")
        self.assertEqual(len(soup.select('[role="math"]')), 3)
        self.assertEqual(soup.sub.text, "S")
        self.assertEqual(soup.sup.text, "3")
        self.assertIn("4/3", plain)
        self.assertIn("πr^3", plain)
        self.assertIn("√(x)", plain)
        self.assertNotIn("displaystyle", rich)
        self.assertFalse(soup.select("img, script, math"))

    def test_legacy_fraction_limits_and_matrix(self):
        text = r"\({4\over 3}\pi\) \(\int_0^r x\,dx\) \(\begin{pmatrix}a&b\\c&d\end{pmatrix}\)"
        soup = BeautifulSoup(math_html(text), "html.parser")
        self.assertIn("4/3", soup.span["aria-label"])
        self.assertEqual(soup.sub.text, "0")
        self.assertEqual(soup.sup.text, "r")
        self.assertIn("a, b; c, d", soup.select("span[role=math]")[-1]["aria-label"])

    def test_unsupported_source_is_escaped(self):
        html = math_html(r'\(\unsupported{<img src=x>}\) after \(r^2\)')
        soup = BeautifulSoup(html, "html.parser")
        self.assertIsNone(soup.find("img"))
        self.assertIn("unsupported", soup.get_text())
        self.assertEqual(soup.sup.text, "2")

    def test_old_duplicate_annotation_preserves_surrounding_text(self):
        text = r"Volume V S = 4 3 π r 3 {\displaystyle V_{S}={4\over 3}\pi r^3} exactly."
        soup = BeautifulSoup(math_html(text), "html.parser")
        self.assertEqual(soup.span.previous_sibling, "Volume ")
        self.assertEqual(soup.span.next_sibling, " exactly.")
        self.assertEqual(soup.span["aria-label"], "V_S=4/3πr^3")

    def test_legacy_short_symbols_and_alphabets(self):
        text = (r"Field Q, {\displaystyle \mathbb {Q},} a σ f {\displaystyle \sigma _{f}} -structure "
                r"with I Q {\displaystyle I_{\mathcal {Q}}} and ≤, {\displaystyle \,\leq,\,} "
                r"notAJ {\displaystyle J}")
        soup = BeautifulSoup(math_html(text), "html.parser")
        self.assertEqual(" ".join(soup.get_text().split()), "Field ℚ, a σf-structure with I𝒬 and ≤, notAJ J")
        self.assertEqual([sub.text for sub in soup.select("sub")], ["f", "𝒬"])

    def test_formula_definitions_preserve_explanations_and_display_wrappers(self):
        page = r"""<dl><dd><math alttext="I_{\mathcal {Q}}(+)"></math> is addition.</dd>
            <dd><math alttext="x"></math> maps to <math alttext="-x"></math>.</dd></dl>
            <p><math alttext="{\displaystyle {\begin{alignedat}{3}a&amp;=1\\b&amp;=2\\\end{alignedat}}}"></math></p>"""
        body = parse_kiwix_article(page, "Definitions")["body"]
        soup = BeautifulSoup(math_html(body), "html.parser")
        self.assertIn("I𝒬(+) is addition.", soup.get_text())
        self.assertIn("x maps to −x.", soup.get_text())
        self.assertEqual(soup.select('[role=math]')[-1]["aria-label"], "a=1\nb=2")

    def test_inline_formula_in_compound_link_label(self):
        markup = math_html(r"An [[\(n\)-ary|Arity]] function in a \(\sigma\) -structure")
        self.assertEqual(BeautifulSoup(markup, "html.parser").get_text(), "An n-ary function in a σ-structure")

    def test_aligned_legacy_rows_are_rendered_once_in_email_and_json(self):
        tex = (r"{\begin{alignedat}{3}{\mathcal {Q}}&=(\mathbb {Q},I_{\mathcal {Q}})"
               r"\\{\mathcal {R}}&=(\mathbb {R},I_{\mathcal {R}})\\\end{alignedat}}")
        text = r"Fields: Q = ( Q, I Q ) R = ( R, I R ) {\displaystyle " + tex + "} after."
        soup = BeautifulSoup(self.convert("MediaWiki to HTML", text)["html"], "html.parser")
        equation = soup.select_one('[role="math"]')
        self.assertEqual(equation.previous_sibling, "Fields: ")
        self.assertEqual(equation.next_sibling, " after.")
        self.assertEqual(len(equation.select("br")), 1)
        self.assertEqual(equation.get_text(), "𝒬=(ℚ,I𝒬)ℛ=(ℝ,Iℛ)")
        content = self.convert("MediaWikiToJSON", text)["document"]["blocks"][0]["content"]
        self.assertTrue(content[1]["display"])
        self.assertEqual(content[1]["latex"], tex)
        self.assertEqual(content[1]["text"], "𝒬=(ℚ,I_𝒬)\nℛ=(ℝ,I_ℛ)")
