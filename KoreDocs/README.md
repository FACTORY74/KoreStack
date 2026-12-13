# KoreDocs

KoreDocs is the suite document subsystem. It provides browser-based document, spreadsheet, and diagram editing on top of the shared suite filesystem, and it also exposes MCP tools for structured editing.

## Why it exists

KoreStack needs native tools for prose, tables, and diagrams that remain local, inspectable, and easy for agents to work with. KoreDocs provides that layer without introducing a separate storage backend.

## What it includes

| App | Purpose | File type |
|---|---|---|
| `KoreDoc` | Markdown-oriented rich document editing | `.koredoc` |
| `KoreSheet` | Sparse-cell spreadsheets and model sheets | `.koresheet` |
| `KoreDiag` | Diagram and 2D vector editing, with SVG interchange | `.korediag` |

KoreSheet opens `.csv` files directly for review. Use **Convert to KoreSheet** in the CSV toolbar to create a separate, editable `.koresheet` copy in the same folder; the source CSV remains unchanged. KoreFile also lists `.html` files and opens them as text rather than rendering them.

## Role in the suite

KoreDocs (port 29610) holds the user-facing documents the agent and the person both edit. It stores everything in the `datauser` tree, the same space KoreAgentNetwork file helpers use, and registers reviewed native JSON skills with KoreAgent for document operations. KoreStack starts and links it.

## Architecture

| Element (`app/`) | Role |
|---|---|
| `documents/` | Format handling for `.koredoc`, `.koresheet`, `.korediag` |
| `api/` | HTTP editing surface |
| `mcp/` | Typed tools for agents |
| `static/` and `KoreUI/UIElements` | The three browser editors |

## Service contract

KoreDocs serves both browser editing and programmatic document access.

- `/ui`, `/doc`, `/sheet`, and `/diag` are the main browser entry points
- `/api/files`, `/api/folders`, `/api/search`, and `/api/sheets/...` cover the HTTP editing surface
- `/api/skills/{name}/invoke` exposes the service-registered native JSON skill interface used by KoreAgent
- `/mcp` remains a separate optional interface for compatible external clients

The live source of truth is the shared filesystem-backed document tree rather than a separate hidden document store.

Existing-file mutation skills require the revision returned by the latest file read. For Agent edits intended for review, `koredocs_proposal_create` stores a pending proposal without changing the source file; the user can inspect its diff and explicitly apply or reject it in KoreDoc or KoreSheet. Applying a proposal uses its base revision and fails with a conflict if the source changed meanwhile.

## Analytical artefacts

Every `.koredoc` is a self-contained artefact with a stable `artifact_id`, a
delimited JSON header, and an immutable revision history. The header holds the
JSON metadata object and is separate from the Markdown body, so structured
pipeline fields remain reliable when an agent edits the body. KoreSheet and
KoreDiag retain metadata in their own JSON documents.

Use a consistent metadata shape for generated analysis, for example:

```json
{
  "artefact_type": "market_analysis",
  "geography": {"country": "GB"},
  "period": {"year": 2026},
  "status": "reviewed",
  "producer": {"service": "KoreAgent", "prompt_version": "market-v2"},
  "source_refs": [{"kind": "dataset", "dataset_id": "companies-q2"}],
  "input_refs": ["artefact-uuid-here"]
}
```

`POST /api/search/metadata` and `koredocs_files_metadata_search` accept exact
field matches, dotted paths, `contains`, `in`, `exists`, and `gt`/`gte`/`lt`/`lte`
operators, plus `$and`, `$or`, and `$not`. File history is available through
`/api/files/{id}/history` and the corresponding MCP tools.


## Install and configuration

- KoreDocs reads suite-level paths from `config/korestack_config.json`
- The live source of truth is the shared `datauser` tree under the configured data root
- Shared UI assets are served from `KoreUI/UIElements/`; keep that folder present when running browser apps

## New user notes

- Start with the UI if you want to inspect files and formats interactively
- Use **All files** in KoreFile to list supported files recursively across the shared `datauser` tree; folder views remain scoped to their selected folder.
- In KoreFile, use Ctrl/Cmd-click to toggle file or folder selections and Shift-click for a range.
  Selection toolbars support bulk move, copy, and delete. Folder copies include the full subtree
  and use a “(copy)” suffix when a destination name already exists.
- Use the MCP endpoint if you want agent tooling to create or edit documents safely
- Treat legacy `korefile.db` content as migration-only; current writes go to the real filesystem

## File formats

- `.koredoc` is markdown-first document content
- `.koresheet` is sparse-cell structured sheet content
- `.korediag` is structured node-and-edge diagram content; it can retain imported SVG artwork without rasterising it

## Troubleshooting

| Problem | What to check |
|---|---|
| UI loads but shared chrome is missing | Confirm `KoreUI/UIElements/` assets are available and mounted correctly |
| Files do not appear where expected | Verify the configured `datauser` path under the suite data root |
| MCP clients cannot connect | Check the configured `/mcp` endpoint and whether KoreDocs is running in HTTP or stdio mode |
| Old data is missing | Confirm you are looking at the live filesystem-backed store, not the legacy migration database |
