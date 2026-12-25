# KoreLibrary

Long-form static and unlinked data — a Project Gutenberg-style ebook store.

## Purpose
Store and serve full-text documents such as ebooks, papers, and other long-form content.
Content is considered static and standalone (no inter-document links required).

## What it does

- Stores long-form text corpora and related metadata
- Serves search and retrieval for book-scale or document-scale content
- Fits data that is durable and standalone rather than link-dense or constantly refreshed

## Reading and chapter navigation

Markdown is rendered locally by the service. Opening a book needs no CDN.
KoreLibrary does not track reading progress, read status or history.
**Start** goes to the beginning. Use **Bookmark** to name a location, the
bookmark selector or **Go** to revisit it, and **Remove** to delete it.
Bookmarks and annotations are shared by all browsers using this installation,
stored in `reading.sqlite3` outside the exported databases. They follow moves
but not copies. Highlights and notes appear with bookmarks under **Bookmarks
& annotations**. Saved text helps relocate marks after edits; deleted or
repeated passages can still require manual repositioning.

Books default to 12px Roboto Mono, 1.8 line spacing and the full available width.
Use **Find / Aa** for
in-book search, text size, spacing and width. **Focus**
reduces distractions. On books
with linked Markdown headings, **Chapter mode** renders just one section at
a time. The chapter selector includes opening pages; switch back to **Full
book** to search all chapters.

The reader builds a separate **Contents** pane from linked tables, lists or
quoted contents in the book. It combines chapter numbers and titles in
separate table cells. When no usable linked contents exist, multiple level
two or three headings provide section links instead. On narrow screens,
expand **Contents** above the text. Chapter links can be bookmarked.

The reader does not rewrite stored Markdown. Future HTML imports also keep
linked chapter targets on headings, named anchors and sections, and retain
book navigation that would otherwise be stripped with site navigation.

## Collections

Open **Manage collections** from the library, or visit `/ui/library/collections`.
The KoreData landing page shows book and word totals across collections.
`GET /status` reports `total_words` overall and per catalog.
Choose **Rename** beside a writable collection to change its display name or
description. The database filename, collection ID and book links stay the same.
Each collection is its own SQLite catalog. Create one for an author, genre or
theme, then select the source collection and filter by title, author or genre.
Select individual books or all matching rows. Changing the filter keeps the
selection, including hidden rows. Choose a destination and confirm **Copy**
or **Move**. A move removes the source books and gives them new destination
links. A missing book or duplicate conflict cancels the entire transfer.
Bundled catalogs can be copied from but not modified.

Names and descriptions travel with the database. Editing details does not
rename its file or change existing book links. **Export** downloads a standalone
snapshot including committed changes. **Import database** reads a trusted
KoreLibrary snapshot into a new catalog and rebuilds its full-text index.
Choose a different name when importing a second copy; existing files are
never overwritten. Searches across all catalogs include copies separately.

**Maintenance** rebuilds full-text search, optimises a writable database and
manages its recycle bin. Deleting a book reserves its ID and explicit marks
until restored or explicitly purged. **Backup** creates a private snapshot
with deleted books, bookmarks and annotations, unlike a portable export. Archive
and delete both take a snapshot before removing a user collection. Restore
uses an unused collection ID, never overwriting an active database. The
default and bundled databases cannot be archived or deleted. Permanently
deleting a snapshot removes that recovery point.

## Imports and health checks

Choose **Import books** in a collection or set **Destination collection** on
the import page. The same destination applies to manual entry, Kiwix search,
catalogue results, viewer URLs and batches. Kiwix and URL imports reject
empty text and obvious cover pages. Short works remain importable. Manual
entries can still be created without text. Duplicate detection is per
destination: Gutenberg ebook numbers identify editions, other Kiwix records
use the archive and article path, and web imports use the page URL.
Matching titles alone do not prevent importing a different edition.

**Build collection** opens `/ui/library/build`. Create the destination in
**Manage collections** first. Confirm the suggested Kiwix server and archive,
then give an exact author name per line (e.g. `Charles Dickens`) and an
optional title filter. The language index defaults to English (`en`).
Discovery uses author and language indexes when available, separates missing
editions from already owned IDs, and skips records without HTML. Choose up
to 500 candidates, analyse them, review scores and overlaps and explicitly
approve the checked books. The builder never replaces existing books.
URL batches can also use **Analyse and review in background**. Direct batch
imports remain synchronous for compatibility.

Background work checkpoints individual books in `builds.sqlite3`. Reopen
**Saved builds** to pause, resume after interruption, retry failures or
review an import report. Source indexes and parsed pages are cached for
24 hours unless refreshed. Failed fetches and conflicting source languages
are reported rather than silently substituted.

**Check health** and **Check all collections** are advisory. Scores weight
completeness (30), structure (20), formatting (15), encoding (15), metadata
(10) and working internal links (10). Empty or cover-only books score zero.
Short works and unresolved anchors are warnings; missing metadata is
informational. Repair only restores recognised anchor placeholders, not
missing source pages or images. Import assessments and collection reports
are cached in `quality.sqlite3`; changing a book invalidates its score.
`GET /api/catalogs/{catalog}/quality` returns scores, findings and pairs.

**Find duplicates** compares normalised text and samples of six-word phrases
within each collection. It estimates containment, not literary equivalence.
Review both books before removing a weaker edition. Translations, adaptations
and anthologies may contain unique material. No scan deletes books.

**Edit** supports a source metadata preview, multiple creators, translators,
illustrators, original and edition dates, Gutenberg release, languages,
subjects, series and volume. Approximate dates such as `c. 380 BCE` are
accepted. A digital release is not treated as the work's publication year.

## Discovery and research

Search across selected collections, browse author, genre, subject and century,
save named searches and pin passages to compare across searches. Title and
author hits take priority over body-only matches across databases. Negative
centuries represent BCE. Saved searches are installation-local.

Search only extracts body excerpts for the returned page of full-text results.
Metadata-only searches skip them. Compressed bodies are read incrementally
until there is enough text surrounding a match.

KoreAgent's `korelibrary_search` returns citation links and character offsets;
pass a collection-qualified `book_id` to request multiple passages. Compare
the exact `quote` with `/api/books/{book_id}/chunk?offset=...&length=...`,
not the highlighted snippet. Chapter names are inferred from headings.
`korelibrary_collection_review` lists collections and reports possible
overlaps. Supply a catalog ID and exact author to check the known Gutenberg
archive for candidate editions. Its build link requires human approval.

## How it fits the suite

KoreLibrary is the KoreData home for books, papers, manuals, and similar long-form sources that should remain queryable by agents and browser tools.

## Troubleshooting

| Problem | What to check |
|---|---|
| Searches return nothing | Confirm content has actually been imported into the active library store |
| Content seems to be in the wrong place | Verify the shared suite data root and the library-specific storage path |

## Status
In development.
