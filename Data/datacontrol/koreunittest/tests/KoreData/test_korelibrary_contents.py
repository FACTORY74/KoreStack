import os
import sys
from pathlib import Path

ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreData"
for path in (ROOT / "KoreLibrary", ROOT / "CommonCode"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.endpoint_api import _parse_gutenberg_html


def test_contents_import_retains_links_and_targets_without_site_navigation():
    body = _parse_gutenberg_html("""
        <body>
          <nav><a href="#home">Site menu</a></nav>
          <header><nav role="doc-toc"><ol>
            <li><a href="#first">First</a></li>
            <li><a href="#second">Second</a></li>
            <li><a href="#last">Last</a></li>
          </ol></nav></header>
          <article>
            <h2 id="first">First</h2><p>The opening.</p>
            <h2><a name="second">Second</a></h2>
            <a name="last"></a><h2>Last</h2>
          </article>
        </body>
    """)["body"]
    assert "Site menu" not in body
    assert "## Contents" in body
    for anchor in ("first", "second", "last"):
        assert f"](#{anchor})" in body
        assert body.count(f'<span id="{anchor}"></span>') == 1
    assert '## <span id="second"></span>Second' in body
    assert body.index("The opening.") < body.index('id="second"')


def test_contents_import_keeps_separate_title_cells_and_section_ids():
    body = _parse_gutenberg_html("""
        <div id="table_of_contents">
          <h2>Contents</h2>
          <table><tr><td><a href="#part-1">I</a></td><td>Arrival</td></tr></table>
        </div>
        <section id="part-1"><h2>Arrival</h2><p>First paragraph.</p></section>
    """)["body"]
    assert "| [I](#part-1) | Arrival |" in body
    assert body.count("Contents") == 1
    assert body.index('<span id="part-1"></span>') < body.index("## Arrival")
    assert "First paragraph." in body
