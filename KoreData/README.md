# KoreData

KoreData is the suite data layer. It presents a unified search and retrieval surface over several local data services so agents and browser tools can query one place instead of integrating each source independently.

## Why it exists

KoreStack needs local, inspectable data sources for research and retrieval. KoreData groups those sources behind a gateway and keeps the storage, scraping, indexing, and retrieval logic inside one subsystem.

## What it includes

| Component | Role | README |
|---|---|---|
| `KoreDataGateway/` | Main gateway and MCP-facing aggregation layer | [KoreDataGateway/README.md](KoreDataGateway/README.md) |
| `KoreFeed/` | RSS ingestion, extraction, storage, and search | [KoreFeed/README.md](KoreFeed/README.md) |
| `KoreLibrary/` | Long-form local library and document corpus | [KoreLibrary/README.md](KoreLibrary/README.md) |
| `KoreReference/` | Reference and encyclopedia-style content service | [KoreReference/README.md](KoreReference/README.md) |
| `KoreGraph/` | Graph-oriented concept connectivity and search expansion | [KoreGraph/README.md](KoreGraph/README.md) |
| `KoreTex/` | Preview structured JSON extracted from text snippets | [KoreTex/README.md](KoreTex/README.md) |
| `KoreScrape/` | Page scraping used to feed the other stores | code only |
| `KoreRAG/` | Retrieval-augmented generation support and chunk storage | code and design status only |


## Role in the suite

KoreDataGateway (port 29603) manages the services and hosts unified browser search.
KoreAgent2 selects the six specialist collections individually, KoreResearch for
compound research, or KoreSavedSearch for stored filters. Execution endpoints
are independent of the decision categories.
The gateway manages its child services: feed 29604, library 29605, RAG 29606,
reference 29607, graph 29608, scrape 29612, and KoreTex 29620.
KoreTex's initial page previews JSON using KoreAgent's configured, loaded local
chat model; it does not yet store snippets or participate in unified search.

## Install and configuration

- Ports, host binding, and enabled child services are defined in `config/korestack_config.json`
- Shared data paths resolve through `KoreCommon/suite_paths.py`
- Feed, library, reference, and graph data live under the configured suite data root, not necessarily inside the repo checkout

## Planned data shape

When new data sources are added, they should usually extend existing KoreData storage patterns instead of creating a new top-level service.

- live and frequently refreshed web sources belong closer to the feed and web-retrieval path
- long-form static text belongs closer to library storage
- encyclopedic linked content belongs closer to reference storage
- niche but queryable corpora can live as named databases under the RAG/chunk-store model when that keeps the service boundary simpler

One concrete planned example is Hansard-style parliamentary data: the intended direction is a curated named database inside the broader KoreData/RAG model, not a standalone KoreHansard service.

### KoreRAG web-managed databases

In **RAG Databases**, use **NEW** to create a database, then **TABLES** to create
structured tables, add TEXT/INTEGER/REAL columns, and add or edit rows. New tables
have an automatically generated integer `id`. Existing ordinary tables with a
single primary key support editing scalar columns; virtual/search tables are
excluded, and chunks use the existing chunk editor to preserve the FTS index.

Use **REMOVE** beside a column in **STRUCTURE AND BROWSING** to permanently
delete it and its values after an internal confirmation dialog. Primary-key,
chunk and last remaining columns are protected. SQLite rejects removal when
indexes, constraints, views or triggers depend on the column; those errors are
shown without discarding the dependencies. Column removal and cleanup of its
filter/navigation settings are committed together, or both are rolled back.

Select filter columns and a column to group navigation by, then **SAVE BROWSING
SETTINGS**. Filters match exact values, navigation links show group counts, and
rows are paged in batches of 100. Up to 200 group suggestions are shown; exact
filter inputs can reach other values. Settings persist inside each database in
`_korerag_table_views`. **EXPLORE** opens the generic table browser when no custom
navigation provider exists. Custom ingest navigation remains unchanged. An
ingestor rebuild can replace edited data and settings.

## First places to look

- Gateway overview: [KoreDataGateway/README.md](KoreDataGateway/README.md)
- Feed service details: [KoreFeed/README.md](KoreFeed/README.md)
- Graph expansion details: [KoreGraph/README.md](KoreGraph/README.md)

## Troubleshooting

| Problem | What to check |
|---|---|
| Gateway starts but child services do not respond | Verify the configured service ports are free and enabled |
| Search returns no results | Confirm the underlying service has ingested or imported data |
| Data appears to be missing after restart | Check that the configured data root points to the expected persistent location |
| MCP or cross-service calls fail | Confirm the gateway URL and `/mcp` endpoint wiring in `config/korestack_config.json` |
