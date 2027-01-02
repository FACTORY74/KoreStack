# KoreDataGateway

The execution hub for KoreData services, unified browser search and saved searches.

## Purpose
Provide a unified API gateway that routes requests to KoreFeed, KoreReference, and KoreLibrary.
Handles content addition, management, and search across all services.

## What it does

- Starts/stops KoreTex with the other child services and links its preview-only
  text-processing page from the home panel. KoreTex storage/search is not yet enabled.
- Aggregates search and retrieval across enabled KoreData child services
- Provides the agent-facing entry point for cross-domain data lookup
- Proxies or coordinates service-owned data operations behind one URL surface
- Hosts the KoreData MCP-facing tool boundary where configured


## Role in the suite

Port 29603. KoreStack starts it with the other KoreData services. KoreAgent calls registered skills through `/api/skills/{skill_name}/invoke`. The browser UI offers cross-domain search with persistent named SavedSearches.

## Research and evidence

`koredata_search` remains an API operation, not an agent tool. Agent2 and AgentLab
route individual lookups to the specialist categories. Gateway-hosted helpers
declare their specialist `category`, including `koredata_search_recent` under
KoreFeed. KoreResearch offers compound research and full-text retrieval by
artifact reference. KoreSavedSearch lists and runs existing named searches.
The browser and scheduled workflows keep their existing endpoints.

Cross-domain searches combine ranked lists using weighted reciprocal rank fusion. A source's native scores are meaningful within its own index. Repeated sources and domains receive diminishing weight during selection.

`koredata_research` takes one to four focused keyword queries. The gateway runs them concurrently, follows up to two leads and reads up to five sources. These budgets apply per invocation. Set `expansion_budget=0` for only the supplied queries. Omitting `domains` allows graph discovery with the default budget. Explicit scopes stay within the supplied domains and require a text source. Use `intent="recent"` for freshness or `intent="background"` to favour attributable passages and reference material.

Each passage includes a verbatim extract of up to 900 characters, a source offset and matching query indices. The reader examines up to 500,000 characters per document or a 16,000-character window around a book match. The assessment counts a query as covered when at least two thirds of its distinct terms occur in a passage. Closely matching sentences with differing numbers or negation are flagged for review. Neither check establishes accuracy. Inspect the linked sources and any gaps before drawing conclusions.

The gateway's **Uptime** page stores its monitored URL in `Uptime/settings.csv` and one HTTP result per UTC hour in `Uptime/hourly.csv`, beneath the normal KoreData data directory. It treats HTTP 2xx and 3xx responses as available.
The hourly grid shows today and the previous six UTC calendar days, advancing one
day at midnight rather than replacing whole weeks. The daily grid shows the current
month and previous eleven months, oldest first, with month/year labels and 31 day
columns. Nonexistent dates are blank; future dates in the current month are grey.
At each UTC month boundary, the oldest month drops out and the new month is added.
Both windows are calculated when the page loads; reload to see updated results.
The URL field and Save URL button share a compact row, stacking on narrow screens.
Saving temporarily disables both controls and announces progress or errors without
discarding the entered URL. An empty URL disables monitoring.

## Troubleshooting

| Problem | What to check |
|---|---|
| Gateway responds but a domain is empty | Check the child service for that domain and whether it has ingested data |
| Aggregated search is incomplete | Confirm the relevant domain service is enabled and reachable |
| Agent tools cannot reach KoreData | Verify the configured gateway URL and `/mcp` path |

## Status
Implemented — the gateway exposes search/read tools plus a narrow KoreLibrary edit surface for book metadata/body updates and anchor repair.
