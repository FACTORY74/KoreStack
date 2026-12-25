# KoreFeed

KoreFeed collects articles from websites, RSS, Atom and JSON feeds. It stores entries in per-domain SQLite databases with FTS5 full-text search. A REST API and browser UI manage feeds, search content, and control how far back entries are kept.

![KoreFeed Web UI](progress/2026-04-06-WebUI.jpeg)

---


## Role in the suite

KoreFeed is the live, frequently refreshed source of news and web content in KoreData. KoreDataGateway aggregates its search with the other KoreData services, so agents and browsers query one surface. KoreStack starts it as part of the stack; its port is `services.korefeed.port` in `config/korestack_config.json`.

On startup the scheduler respects saved next polls and last-fetch times. Overdue feeds can queue together and are processed by a single worker.

---

## Browser UI

| URL | Purpose |
|---|---|
| `http://<host>:<services.korefeed.port>/` | Home — manage domains, search across all feeds |
| `http://<host>:<services.korefeed.port>/web/{domain}` | Domain view — feeds, entries, management |
| `http://<host>:<services.korefeed.port>/web/{domain}/{id}` | Full entry including extracted page text |
| `http://<host>:<services.korefeed.port>/web/search?q=…` | Full-text search (optionally scoped to a domain) |
| `http://<host>:<services.korefeed.port>/api/docs` | Interactive Swagger API documentation |

### Domain view features

#### Collect news from a website

In **Add Feed**, choose **Website (news articles)**. Enter a name, a homepage
or section URL such as `https://www.defensenews.com/`, and the polling interval.
For the API, set `"feed_type": "web"` in the add or update request.

KoreFeed ranks headline links on the same site, drops tracking parameters and
skips navigation, adverts, labelled promotions, video pages and author profiles.
An about section within an editorial path can lead to individual stories.
On pages marked as articles, short linked recommendation cards are separated
from the main text. A labelled publication date near the headline can supply
the date when structured publication metadata is absent.
If the page has few headlines it can check up to three sections. When there
are no story links, it can use an advertised RSS or Atom feed or a JSON listing.
It does not execute JavaScript or unlock restricted articles.

Each poll considers up to 30 candidates and stops after 20 qualifying stories,
including cached ones. KoreFeed checks the article body, uses publisher dates
for the domain's age filter, and merges links to the same canonical URL. If
no date is available it uses the poll time. High quality web articles can be
reused for six hours after insertion. Select the feed to see the latest counts.

#### Feeds panel

Select a row to see **Feed quality** in the Edit Feed panel. The last poll
reports mean article quality (0–1), assessed items, missing articles,
RSS summaries and duplicate URLs (including content upgrades). Failed page reads
without fallback content score zero. A mean of at least 0.5 earns Good Feed.
Article metadata records the extraction method, word count and quality reasons.
The score estimates useful searchable text, not factual accuracy.

New entries queue a receipt in the same database transaction. Domain startup or
the next insert retries outstanding receipts without recreating pruned history.

| Column | Description |
|---|---|
| Name | Feed label |
| Rate | Update interval in minutes — click to edit inline |
| Entries | Current live entry count for that feed |
| Next | Minutes until the next scheduled poll |
| ↻ | Trigger an immediate re-ingest (bypasses the rate gate) |
| ✕ | Remove the feed |

**Sequence feeds** sets the next polls for this domain in the displayed order.
Choosing 10m makes the first feed due in 10 minutes, the second in 20, and so on.
Choose 1m, 10m, 20m or 100m to apply immediately. This is a one-time adjustment,
not a change to polling rates or fetch history. Saved times survive restarts.
After each successful poll the normal rate resumes. An active poll is not interrupted.

The domain page refreshes every five seconds when idle (no scroll jump).

#### Entries panel

Choose a source beside Search, or click its entry count in the Feeds table.
The filter starts at the newest matching entries and stays active across pages.
Choose **All sources** to clear it. Search still covers the whole domain.

#### Manage Entries panel

Choose an **Entry Age Category** from the dropdown to control which entries are accepted and kept:

| Mode | Behaviour |
|---|---|
| **No limit** | All entries are stored regardless of publication date |
| **Days Previous** | Rolling window — skip (and optionally purge) entries older than N days. Good for fast-moving feeds like AI news where you only care about the last 30 days |
| **Calendar Period** | Fixed date range — only accept entries within a start/end date. Good for building reference archives like "World news 2025" |

Both modes apply as an **ingest gate** (new entries outside the window are silently skipped) and provide a **purge button** to remove existing entries that fall outside the configured range.

Entries can also be bulk-deleted by feed.

---

## REST API

Full interactive reference at `http://<host>:<services.korefeed.port>/api/docs`.

### Feeds

```http
GET    /api/feeds                        List all configured feeds
POST   /api/feeds                        Add a new feed
DELETE /api/feeds/{feed_id}              Remove a feed
PATCH  /api/feeds/{feed_id}/rate         Update a feed's polling interval (minutes)
```

**Add a feed**

```sh
curl -X POST http://<host>:<services.korefeed.port>/api/feeds \
  -H "Content-Type: application/json" \
  -d '{
    "domain": "tech",
    "name": "TechCrunch",
    "url": "https://techcrunch.com/feed/",
    "update_rate": 30
  }'
```

**Change polling interval**

```sh
curl -X PATCH "http://<host>:<services.korefeed.port>/api/feeds/<feed_id>/rate?minutes=60"
```

### Domains

```http
GET    /api/domains                      List domains with entry counts
POST   /api/domains                      Create a new empty domain
DELETE /api/domains/{domain}             Delete a domain and all its data
POST   /api/domains/{domain}/rename      Rename a domain
```

### Content

```http
GET /api/domains/{domain}/entries                   Paginated entries (limit, offset)
GET /api/domains/{domain}/entries/{entry_id}        Single entry with full content
DELETE /api/domains/{domain}/entries/{entry_id}     Delete a single entry
DELETE /api/domains/{domain}/entries                Bulk-delete by feed_name or older_than_days
POST /api/domains/{domain}/entries/bulk-delete      Delete a list of entry IDs
```

**Get entries for a domain**

```sh
curl "http://<host>:<services.korefeed.port>/api/domains/tech/entries?limit=50&offset=0"
```

### Search

```http
GET /api/search?q={query}                      Search all domains (FTS5/BM25)
GET /api/search?q={query}&domain={domain}      Search within one domain
GET /api/search?q={query}&full=true            Include full page text in results
```

```sh
curl "http://<host>:<services.korefeed.port>/api/search?q=artificial+intelligence&domain=tech"
```

Search uses SQLite FTS5 with a `unicode61` tokenizer and BM25 ranking — results match whole words only, not substrings.

---

## How ingestion works

1. **APScheduler** runs an interval job for each feed at its configured rate.
2. The job calls `_enqueue()` which reloads the feed from disk and checks `last_fetched_at`. If the feed was fetched recently (within its rate window), it is skipped with a log message.
3. A single background worker thread drains the queue one feed at a time using the configured feed type.
4. KoreFeed checks the domain's **Entry Age Category** before fetching dated RSS entries and after extracting website publication dates.
5. KoreFeed filters navigation, advertising, sharing controls, related links and comments. It compares dedicated article bodies, structured JSON-LD, Trafilatura and semantic HTML with embedded RSS content and summaries. Substantial publisher text gets preference over similarly scored generic page text. The chosen method and quality are stored with the article.
6. Entries are deduplicated by URL. A better extraction can refresh the existing record and search index without creating another receipt. A shorter replacement must match a substantial body inside the old page followed directly by a recognised comments or related-links section.
7. On success, `last_fetched_at` is written to the feed JSON file — this gate survives server restarts.

---

## Data storage

| Path | Contents |
|---|---|
| `feeds/{domain}.json` | Feed inventory per domain (auto-created) |
| `data/{domain}.db` | SQLite database for each domain (auto-created) |
| `config/` | Server configuration (host, port, data/feeds dirs) |

Each domain database contains:

- `entries` table — id, feed\_name, headline, url, published, metadata (JSON), page\_text, ingested\_at, deleted flag
- `entries_fts` — FTS5 virtual table mirroring headline and page\_text for fast full-text search
- `domain_settings` — per-domain key/value store for the entry age gate configuration

Deletions are **soft deletes** — the URL is preserved for deduplication but content is blanked and the entry is excluded from all queries.

---

## Project layout

```
KoreFeed/
├── main.py                  Entry point — starts uvicorn
├── requirements.txt         Python dependencies
├── config/                  Server config (host, port, paths)
├── feeds/                   Per-domain feed JSON files (auto-created)
├── data/                    SQLite databases, one per domain (auto-created)
└── app/
    ├── api.py               FastAPI routes — REST API + web UI
    ├── database.py          SQLite helpers, FTS5 search, age-gate settings
    ├── feed_manager.py      Feed JSON CRUD, domain lifecycle
    ├── ingest.py            RSS fetching, page extraction, scheduler, rate gate
    ├── config.py            Config loader
    ├── version.py           Version string
    └── templates/           Jinja2 HTML templates
        ├── base.html        Layout, shared CSS
        ├── index.html       Home page
        ├── domain.html      Domain view (feeds + entries + management)
        ├── entry.html       Single entry view
        └── search.html      Search results
```
