"""Exercise website polls against synthetic publisher pages and real temporary stores."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from bs4 import BeautifulSoup


ROOT = Path(os.environ["KORESTACK_ROOT"])
DATA = ROOT / "KoreData"
sys.path[:0] = [str(DATA / "KoreFeed"), str(DATA), str(DATA / "CommonCode"), str(ROOT / "KoreCommon")]
_TEMP = tempfile.TemporaryDirectory()
os.environ["KOREDATA_DATA_DIR"] = _TEMP.name

from app import database, feed_manager, ingest
from app.web_articles import discover


BASE = "https://www.example.test/"
BODY = " ".join(f"The research team reported finding number {n} in its survey." for n in range(36))


def article(title, body=BODY, date="2026-12-18T22:15:00-04:00", canonical=""):
    return f"""
        <meta property="article:published_time" content="{date}">
        <link rel="canonical" href="{canonical}">
        <main><h1>{title}</h1><div class="wp-block-post-content">
        <p>{body}</p><div class="dfp-ad">BUY NOW</div><aside>Read these other stories</aside>
        <div class="newsletter-signup">Join our mailing list</div></div>
        <div class="author-bio">About the reporter</div></main>
    """


class WebsitePollTests(unittest.TestCase):
    @classmethod
    def tearDownClass(cls):
        database.release_all_cached_connections()
        _TEMP.cleanup()

    def poll(self, pages, *, repeat=False):
        domain = self._testMethodName
        feed_manager.create_domain(domain)
        feed = feed_manager.add_feed(domain, "Example", BASE, 60, "web")
        calls = []

        def serve(request):
            self.assertEqual(request.url.host, "www.example.test")
            path = request.url.raw_path.decode()
            calls.append(path)
            page = pages[path]
            return page if isinstance(page, httpx.Response) else httpx.Response(200, html=page)

        for _ in range(2 if repeat else 1):
            client = httpx.Client(transport=httpx.MockTransport(serve))
            with patch.object(ingest.httpx, "Client", return_value=client):
                ingest.ingest_feed(feed)
        stored = feed_manager.get_feed(feed["id"])
        with database.db_connection(domain) as db:
            rows = db.execute("SELECT * FROM entries").fetchall()
        return rows, calls, stored["diagnostics"]

    def test_homepage_filters_promotions_and_collapses_tracking_variants(self):
        index = """
            <nav><a href="/latest">All the latest news stories</a></nav>
            <main>
              <a href="/author/example/">Meet the news team</a>
              <a href="/video/2026/12/18/a-film/">Watch this film</a>
              <a href="/2026/12/18/story/?utm_medium=social"><img></a>
              <h3><a href="https://example.test/2026/12/18/story/#top">New research survey results</a></h3>
              <article><b>Sponsored by Acme</b><a href="/acme">A new product for you</a></article>
              <div class="ad-slot"><a href="/buy">Buy this product today</a></div>
              <li class="wp-block-post"><a href="/offer"><img></a><h3><a href="/offer">Whitepaper: Our report</a></h3></li>
              <a href="https://another.example.test/story">Other publisher story here</a>
            </main>"""
        rows, calls, stats = self.poll({"/": index, "/2026/12/18/story/": article("New research survey results")}, repeat=True)
        self.assertEqual(calls, ["/", "/2026/12/18/story/", "/"])
        self.assertEqual(stats["reused"], 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["published"], "2026-12-19 02:15:00")
        self.assertEqual(rows[0]["page_text"], BODY)

    def test_duplicate_link_does_not_end_section_discovery(self):
        index = '<main><a href="/world">World</a><a href="/science">Science</a></main>'
        section = '<a href="/">Home</a><article><header><h2><a href="/one">First report</a></h2></header></article>'
        rows, calls, _ = self.poll({
            "/": index, "/world": section, "/science": section + '<h2><a href="/two">Second report</a></h2>',
            "/one": article("First report"), "/two": article("Second report", BODY + " Closing paragraph."),
        })
        self.assertEqual(calls.count("/one"), 1)
        self.assertEqual({row["headline"] for row in rows}, {"First report", "Second report"})

    def test_rejects_long_index_and_sponsored_story(self):
        index = "<main><h1>Latest</h1>" + "".join(
            f'<article><h2><a href="/{n}">Story {n}</a></h2><p>{BODY}</p></article>' for n in range(6)
        ) + "</main>"
        for page in (index, article("Sponsored content: The guide"), article("Brief", "Only a teaser.")):
            self.assertFalse(ingest._assess_html(page, BASE)[0])

    def test_editorial_section_and_standalone_story_with_recommendations(self):
        path = "/articles/about-us/research/new-survey-findings"
        listing = f"""<main><article><h3>Survey findings</h3><a href="{path}">Read article</a></article>
            <a href="/about-us/our-research-team">Meet our research team</a>
            <a href="/services/Cookies_notice">Read the cookies notice</a>
            <a href="/articles/about-us/cookie-policy">Our site cookie policy</a></main>"""
        cards = '<article><h3>More findings</h3><p>Other coverage</p><a href="/other">Read article</a></article>' * 4
        page = f"""<meta property="og:type" content="article"><main><h1>Survey findings</h1>
            <span>19 DEC. 2026</span><span>Publication date</span><p>{BODY}</p>{cards}
            <section><p>Subscribe to our newsletter for more.</p><a href="/join">Join</a></section></main>"""
        rows, calls, _ = self.poll({"/": listing, path: page})
        self.assertEqual(calls, ["/", path])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["published"], "2026-12-19 00:00:00")
        self.assertIn("finding number 35", rows[0]["page_text"])
        self.assertNotIn("Other coverage", rows[0]["page_text"])
        self.assertNotIn("newsletter", rows[0]["page_text"])
        self.assertFalse(ingest._assess_html(page.replace(BODY, ""), BASE)[0])

    def test_primary_article_survives_related_story_grid(self):
        cards = '<article><h2><a href="/more">Other coverage</a></h2></article>' * 4
        html = f"""
            <meta property="article:published_time" content="2026-12-20T14:28:02Z">
            <main><article>
              <header><h1>Research team survey findings</h1><p>Introductory summary</p></header>
              <div class="entry"><p>{BODY}</p><a data-ad-slot="box">Buy now</a>
                <p>Concluding remarks.</p><aside>Newsletter</aside>
              </div>
              <p>In this story</p><div>More from this author</div>
            </article><section class="related">{cards}</section></main>"""
        for page in (html, html.replace('class="related"', 'class="other"')):
            ok, title, text, published, _ = ingest._assess_html(page, BASE)
            self.assertTrue(ok)
            self.assertEqual(title, "Research team survey findings")
            self.assertEqual(published, "2026-12-20 14:28:02")
            self.assertEqual(text, BODY + "\n\nConcluding remarks.")

    def test_external_read_more_link_does_not_turn_teaser_into_article(self):
        teaser = " ".join(BODY.split()[:90])
        page = f"""<main><article><h1>Short report</h1><div class="entry">
            <p>{teaser}</p><p>Read the full story on <a href="https://other.test/">
            another publication with this long headline for the entire report</a></p>
            </div></article></main>"""
        self.assertFalse(ingest._assess_html(page, BASE)[0])

    def test_short_publisher_body_beats_social_controls(self):
        body = " ".join(BODY.split()[:140])
        html = article("Research survey", body).replace("About the reporter", "Share Copied to clipboard " * 25)
        with patch.object(ingest.trafilatura, "bare_extraction", return_value={"text": body}):
            ok, _, text, _, _ = ingest._assess_html(html, BASE)
        self.assertTrue(ok)
        self.assertEqual(text, body)

    def test_dates_redirects_and_canonical_duplicates(self):
        pages = {
            "/": "".join(f'<h2><a href="/?id={n}&amp;utm_source=test">Survey report {n}</a></h2>' for n in range(5)),
            "/?id=0": httpx.Response(302, headers={"Location": "https://ads.example.org/ad"}),
            "/?id=1": article("Old report", BODY + " Archive.", date="2024-01-01"),
            "/?id=2": article("New report", canonical="/report"),
            "/?id=3": article("Reprint", BODY + " Reprint.", canonical="/report#hero"),
            "/?id=4": article("Copy"),
        }
        settings = {"mode": "calendar_period", "start_date": "2026-12-19", "end_date": "2026-12-19",
                    "max_entries_enabled": False}
        with patch.object(ingest, "get_domain_age_settings", return_value=settings):
            rows, _, stats = self.poll(pages)
        self.assertEqual(stats["outside_window"], 1)
        self.assertEqual(stats["failed"], 1)
        self.assertEqual([row["url"] for row in rows], [BASE + "report"])

    def test_advertised_feed_for_script_only_homepage(self):
        rows, _, _ = self.poll({
            "/": '<link rel="alternate" type="application/rss+xml" href="/feed/"><main id="app"></main>',
            "/feed/": '<rss version="2.0"><channel><item><link>https://example.test/report</link></item></channel></rss>',
            "/report": article("Research team survey results"),
        })
        self.assertEqual([row["headline"] for row in rows], ["Research team survey results"])

    def test_news_ranks_above_weak_links(self):
        index = '<a href="/some-long-other-link">Read more</a><h2><a href="/story">Team reports survey findings</a></h2>'
        stories, _ = discover(BeautifulSoup(index, "html.parser"), BASE)
        self.assertEqual(stories[0], BASE + "story")

    def test_poll_stops_after_enough_articles_and_limits_failed_attempts(self):
        index = "".join(f'<h2><a href="/news/{n}">Research team survey {n}</a></h2>' for n in range(100))
        pages = {"/": index, "/news/0": httpx.Response(503)}
        for n in range(1, 25):
            pages[f"/news/{n}"] = article(f"Research team survey {n}", BODY + f" Result {n}.")
        with patch.object(ingest, "_WEB_STORY_LIMIT", 3), patch.object(ingest, "_WEB_PAGE_LIMIT", 6):
            rows, calls, stats = self.poll(pages)
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(calls), 5)
        self.assertEqual(stats["candidates"], 6)
        self.assertEqual(stats["failed"], 1)

    def test_json_listing_fallback_preserves_publisher_date(self):
        rows, calls, _ = self.poll({
            "/": '<main id="app"></main>',
            "/api/": httpx.Response(200, json={"items": [{"url": "/release", "date": "2026-01-12"}]}),
            "/release": article("Research team survey results"),
        })
        self.assertEqual(calls, ["/", "/api/", "/release"])
        self.assertEqual(rows[0]["published"], "2026-01-12 00:00:00")
