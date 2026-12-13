# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# MCP tools for KoreDocs — assembler module.
#
# Defines the shared mcp instance (re-exported from _mcp_instance), cross-type public
# helpers, and cross-type MCP tools, then imports the per-document-type sub-modules
# (koredoc_mcp, koresheet_mcp, korediag_mcp) to register their tools.
#
# Cross-type MCP tools:
#   list_supported_types()      -- list all document types KoreDocs can create
#   search_files(query, ...)    -- full-text search across all document types
#
# server.py imports mcp, FORMAT_INFO, and the sheet functions from this module.
#
# Related modules:
#   - app/_mcp_shared.py    -- shared folder/file helpers
#   - app/koredoc_mcp.py    -- .koredoc document tools
#   - app/koresheet_mcp.py  -- .koresheet spreadsheet tools
#   - app/korediag_mcp.py     -- .korediag diagram tools
#   - app/server.py         -- mounts mcp into the FastAPI app
# MARK: FUNCTIONS
# Function inventory:
# - list_supported_types: Lists supported types for this module.
# - search_files: Implements the search files operation for this module.
# - search_files_by_metadata: Implements the search files by metadata operation for this module.
# - get_file: Returns file for this module.
# - list_files: Lists files for this module.
# - list_folders: Lists folders for this module.
# - get_folder_structure: Returns folder structure for this module.
# - get_file_format_info: Returns file format info for this module.
# - create_file: Creates file for this module.
# - update_file: Updates file for this module.
# - delete_file: Deletes file for this module.
# - koredocs_types_list: Implements the koredocs types list operation for this module.
# - koredocs_files_search: Implements the koredocs files search operation for this module.
# - koredocs_files_metadata_search: Implements the koredocs files metadata search operation for this module.
# - koredocs_file_history_list: Implements the koredocs file history list operation for this module.
# - koredocs_file_history_get: Implements the koredocs file history get operation for this module.
# - koredocs_file_get: Implements the koredocs file get operation for this module.
# - koredocs_files_list: Implements the koredocs files list operation for this module.
# - koredocs_folders_list: Implements the koredocs folders list operation for this module.
# - koredocs_folder_structure_get: Implements the koredocs folder structure get operation for this module.
# - koredocs_file_format_get: Implements the koredocs file format get operation for this module.
# - koredocs_folder_create: Implements the koredocs folder create operation for this module.
# - koredocs_file_create: Implements the koredocs file create operation for this module.
# - koredocs_file_update: Implements the koredocs file update operation for this module.
# - koredocs_file_delete: Implements the koredocs file delete operation for this module.
# ====================================================================================================

from __future__ import annotations

from typing import Any, Optional
from typing import Annotated, Literal

from ..documents.korefile import service as korefile
from .shared import (
    ALLOWED_EXTENSIONS,
    _normalise_folder_path,
    _folder_tree,
    _folder_tree_with_files,
    _folder_id_for_path,
    _create_serialized_file,
    _require_revision,
)

KoreFileType = Literal['koredoc', 'koresheet', 'korediag']


# ── Cross-type public functions ────────────────────────────────────────────

def list_supported_types() -> list[dict]:
    """Return all supported KoreDocs file types with extensions, schema summaries, and examples."""
    return [FORMAT_INFO[key] for key in sorted(FORMAT_INFO)]


def search_files(
    query: Annotated[str, 'Search query. Supports words and quoted phrases.'],
    type: Annotated[Optional[KoreFileType], 'Optional document type filter.'] = None,
    folder_path: Annotated[Optional[str], 'Optional folder path such as "/" or "/01-misc".'] = None,
    limit: Annotated[int, 'Maximum number of results, between 1 and 200.'] = 20,
) -> list[dict]:
    """Full-text search across KoreFile documents."""
    ext = type.lstrip('.') if type else None
    if ext and ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f'Unsupported type: {type}')
    if limit < 1 or limit > 200:
        raise ValueError('limit must be between 1 and 200')
    return korefile.search(
        query,
        ext=ext,
        folder_path=_normalise_folder_path(folder_path) if folder_path else None,
        limit=limit,
    )


def search_files_by_metadata(
    metadata_filter: Annotated[dict, 'Structured JSON filter. Use dotted paths and operators: eq, ne, contains, in, exists, gt, gte, lt, lte; combine with $and, $or, $not.'],
    type: Annotated[Optional[KoreFileType], 'Optional document type filter.'] = None,
    folder_path: Annotated[Optional[str], 'Optional folder path such as /Research.'] = None,
    limit: Annotated[int, 'Maximum number of results, between 1 and 200.'] = 20,
) -> list[dict]:
    """Find artefacts by exact, nested, and range metadata criteria."""
    ext = type.lstrip('.') if type else None
    if ext and ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f'Unsupported type: {type}')
    return korefile.search_metadata(
        metadata_filter,
        ext=ext,
        folder_path=_normalise_folder_path(folder_path) if folder_path else None,
        limit=limit,
    )


def get_file(id: int) -> dict:
    """Retrieve a KoreFile document by id, including full content."""
    file = korefile.get_file(id, include_content=True)
    if file is None:
        raise ValueError(f'File not found: {id}')
    return file


def list_files(
    folder_path: Optional[str] = None,
    type: Annotated[Optional[KoreFileType], 'Optional document type filter.'] = None,
) -> list[dict]:
    """List KoreFile documents, returning metadata only.

    Omit folder_path or pass an empty string to list all documents. Pass an
    explicit path such as "/" or "/01-misc" to list only that folder.
    """
    ext = type.lstrip('.') if type else None
    if ext and ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f'Unsupported type: {type}')
    if folder_path is None or not folder_path.strip():
        return korefile.list_files(ext=ext)
    return korefile.list_files(folder_path=_normalise_folder_path(folder_path), ext=ext)


def list_folders() -> list[dict]:
    """Return the KoreFile folder tree."""
    return _folder_tree()


def get_folder_structure() -> list[dict]:
    """Navigation starting point: return the folder tree with document summaries."""
    return _folder_tree_with_files()


def get_file_format_info(
    type: Annotated[KoreFileType, 'Document type: koredoc, koresheet, or korediag.'],
) -> dict:
    """Return canonical schema, example content, and authoring notes for a KoreDocs file type."""
    return FORMAT_INFO[type]


def create_file(
    folder_path: Annotated[str, 'Folder path in the shared KoreDocs/datauser tree, such as "/" or "/Projects". Missing folders are created.'],
    name: Annotated[str, 'Filename ending in .koredoc, .koresheet, or .korediag.'],
    content: Annotated[str, 'Complete serialized file content. For .koredoc use Markdown. For .koresheet and .korediag use JSON serialized as a string.'],
    metadata: Annotated[Optional[dict], 'Optional metadata object. If omitted, KoreDocs extracts metadata from content where possible.'] = None,
) -> dict:
    """Create a KoreDocs file.

    Use:
    - .koredoc: Markdown text, optionally with YAML frontmatter.
    - .koresheet: JSON object {version, meta, cols, rows, cells}, serialized as a string.
    - .korediag: JSON object {koreDiag, id, title, settings, nodes, edges}, serialized as a string.

    The content argument must be the complete serialized file content.
    """
    ext = name.rsplit('.', 1)[-1] if '.' in name else ''
    return _create_serialized_file(folder_path, name, ext, content, metadata)


def update_file(
    id: Annotated[int, 'KoreDocs file id.'],
    content: Annotated[str, 'Complete replacement file content. For .koredoc use Markdown. For .koresheet and .korediag use JSON serialized as a string.'],
    expected_revision: Annotated[int, 'Required revision from the latest file read. On conflict, reread the file and reapply only the intended changes.'],
    metadata: Annotated[Optional[dict], 'Optional replacement metadata object. If omitted, KoreDocs extracts metadata from content where possible.'] = None,
    metadata_patch: Annotated[Optional[dict], 'Optional deep merge patch for existing metadata. Cannot be combined with metadata.'] = None,
) -> dict:
    """Overwrite a KoreDocs file's complete content.

    Use:
    - .koredoc: Markdown text, optionally with YAML frontmatter.
    - .koresheet: JSON object {version, meta, cols, rows, cells}, serialized as a string.
    - .korediag: JSON object {koreDiag, id, title, settings, nodes, edges}, serialized as a string.
    """
    expected_revision = _require_revision(expected_revision)
    updated = korefile.update_file(id, content, metadata, metadata_patch, expected_revision=expected_revision)
    if updated is None:
        raise ValueError(f'File not found: {id}')
    return updated


def delete_file(
    id: Annotated[int, 'KoreDocs file id.'],
    expected_revision: Annotated[int, 'Required revision from the latest file read. On conflict, reread the file before retrying.'],
) -> dict:
    """Delete a KoreDocs file by id."""
    expected_revision = _require_revision(expected_revision)
    if not korefile.delete_file(id, expected_revision=expected_revision):
        raise ValueError(f'File not found: {id}')
    return {'ok': True, 'id': id}


# ── Cross-type MCP tools ───────────────────────────────────────────────────

def koredocs_types_list() -> list[dict]:
    """Canonical prefixed alias for list_supported_types."""
    return list_supported_types()


def koredocs_files_search(
    query: Annotated[str, 'Search query. Supports words and quoted phrases.'],
    type: Annotated[Optional[KoreFileType], 'Optional document type filter.'] = None,
    folder_path: Annotated[Optional[str], 'Optional folder path such as "/" or "/01-misc".'] = None,
    limit: Annotated[int, 'Maximum number of results, between 1 and 200.'] = 20,
) -> list[dict]:
    """Canonical prefixed alias for search_files."""
    return search_files(query=query, type=type, folder_path=folder_path, limit=limit)


def koredocs_files_metadata_search(
    metadata_filter: Annotated[dict, 'Structured JSON metadata filter. Example: {"artefact_type":"market_analysis","geography.country":"GB","period.year":{"gte":2025}}.'],
    type: Annotated[Optional[KoreFileType], 'Optional document type filter.'] = None,
    folder_path: Annotated[Optional[str], 'Optional folder path.'] = None,
    limit: Annotated[int, 'Maximum results, between 1 and 200.'] = 20,
) -> list[dict]:
    """Search artefacts using structured metadata rather than filename or body words."""
    return search_files_by_metadata(metadata_filter, type=type, folder_path=folder_path, limit=limit)


def koredocs_file_history_list(
    id: Annotated[int, 'KoreDocs file id.'],
    limit: Annotated[int, 'Maximum revisions, between 1 and 200.'] = 50,
) -> list[dict]:
    """List immutable content-and-metadata revisions for an artefact."""
    return korefile.list_history(id, limit)


def koredocs_file_history_get(
    id: Annotated[int, 'KoreDocs file id.'],
    revision: Annotated[str, 'Revision token returned by koredocs_file_history_list.'],
) -> dict:
    """Retrieve a historical artefact snapshot, including content and metadata."""
    return korefile.get_history_revision(id, revision)


def koredocs_file_get(id: int) -> dict:
    """Canonical prefixed alias for get_file."""
    return get_file(id)


def koredocs_files_list(
    folder_path: Optional[str] = None,
    type: Annotated[Optional[KoreFileType], 'Optional document type filter.'] = None,
) -> list[dict]:
    """Canonical prefixed alias for list_files."""
    return list_files(folder_path=folder_path, type=type)


def koredocs_folders_list() -> list[dict]:
    """Canonical prefixed alias for list_folders."""
    return list_folders()


def koredocs_folder_structure_get() -> list[dict]:
    """Canonical prefixed alias for get_folder_structure."""
    return get_folder_structure()


def koredocs_file_format_get(
    type: Annotated[KoreFileType, 'Document type: koredoc, koresheet, or korediag.'],
) -> dict:
    """Canonical prefixed alias for get_file_format_info."""
    return get_file_format_info(type)


def koredocs_folder_create(
    path: Annotated[str, 'Folder path in the shared KoreDocs/datauser tree, such as "/Projects/Calcs". Missing parents are created automatically.'],
) -> dict:
    """Create a folder in the KoreDocs file tree and return the resulting folder record.

    Prefer this tool when the user wants KoreDocs-native folder organisation or needs a
    folder record back from the tool. Generic filesystem folder creation under the shared
    datauser root can also be handled by FileAccess when ids and KoreDocs-specific semantics
    are not needed.
    """
    normalized = _normalise_folder_path(path)
    _folder_id_for_path(normalized, create=True)
    folder = korefile.get_folder_by_path(normalized)
    if folder is None:
        raise ValueError(f'Folder not found after create: {normalized}')
    return folder


def koredocs_file_create(
    folder_path: Annotated[str, 'Folder path in the shared KoreDocs/datauser tree, such as "/" or "/Projects". Missing folders are created.'],
    name: Annotated[str, 'Filename ending in .koredoc, .koresheet, or .korediag.'],
    content: Annotated[str, 'Complete serialized file content.'],
    metadata: Annotated[Optional[dict], 'Optional metadata object.'] = None,
) -> dict:
    """Create a file in the KoreDocs file tree.

    Prefer this tool when you want a KoreDocs-native typed file plus the returned metadata/id.
    For generic plain-text or CSV writes under the shared datauser root, FileAccess is often the
    simpler tool. For documents use koredocs_doc_create; for spreadsheets prefer the semantic
    sheet tools (koredocs_sheet_table_create, koredocs_sheet_compounding_schedule_create)
    over raw file creation.
    """
    return create_file(folder_path=folder_path, name=name, content=content, metadata=metadata)


def koredocs_file_update(
    id: Annotated[int, 'KoreDocs file id.'],
    content: Annotated[str, 'Complete replacement file content.'],
    expected_revision: Annotated[int, 'Required revision from the latest file read. On conflict, reread the file and reapply only the intended changes.'],
    metadata: Annotated[Optional[dict], 'Optional replacement metadata object.'] = None,
    metadata_patch: Annotated[Optional[dict], 'Optional deep merge patch for existing metadata.'] = None,
) -> dict:
    """Canonical prefixed alias for update_file."""
    return update_file(id=id, content=content, expected_revision=expected_revision, metadata=metadata, metadata_patch=metadata_patch)


def koredocs_file_delete(
    id: Annotated[int, 'KoreDocs file id.'],
    expected_revision: Annotated[int, 'Required revision from the latest file read. On conflict, reread the file before retrying.'],
) -> dict:
    """Canonical prefixed alias for delete_file."""
    return delete_file(id=id, expected_revision=expected_revision)


# ── Sub-module imports — triggers @mcp.tool() registration for each type ──

from . import tools_koredoc as _koredoc_mcp  # noqa: E402, F401
from . import tools_koresheet as _koresheet_mcp  # noqa: E402, F401
from ..documents.koresheet import core as _koresheet_core  # noqa: E402, F401
from . import tools_korediag as _korediag_mcp  # noqa: E402, F401

# ── FORMAT_INFO — defined after sub-module imports so helpers are available ─

FORMAT_INFO: dict[str, Any] = {
    'koredoc': {
        'type': 'koredoc',
        'extension': '.koredoc',
        'content_type': 'text/markdown',
        'notes': [
            'Content is Markdown text.',
            'YAML frontmatter is optional and may include title and tags.',
            'The content argument for create_file/update_file must be the complete serialized document.',
        ],
        'schema': {
            'type': 'string',
            'description': 'Markdown text, optionally beginning with YAML frontmatter between --- delimiters.',
        },
        'example': '---\ntitle: Project Notes\ntags: notes, project\n---\n\n# Project Notes\n\nWrite Markdown here.\n',
    },
    'koresheet': {
        'type': 'koresheet',
        'extension': '.koresheet',
        'content_type': 'application/json',
        'notes': [
            'Content is a JSON object serialized as a string.',
            'Only non-default cells are stored in cells.',
            'Cell addresses use A1 notation. Cell values can include formula strings beginning with =.',
            'Prefer semantic creation tools over raw JSON: use koredocs_sheet_compounding_schedule_create for compound-interest calculators, koredocs_sheet_table_create for table-shaped spreadsheets, and koredocs_sheet_create only when explicit A1 cells are required.',
        ],
        'recommended_tools': [
            {
                'tool': 'koredocs_sheet_compounding_schedule_create',
                'use_when': 'Compound interest calculator, investment growth schedule, savings projection, or yearly compounding model.',
                'required_args': ['folder_path', 'name', 'principal', 'annual_rate', 'years'],
                'verify_with': 'koredocs_sheet_range_read using the returned id and range A1:D14 for a 10-year schedule.',
            },
            {
                'tool': 'koredocs_sheet_table_create',
                'use_when': 'New spreadsheet from named columns plus initial rows.',
                'required_args': ['folder_path', 'name', 'headers'],
                'verify_with': 'koredocs_sheet_preview or koredocs_sheet_table_read.',
            },
            {
                'tool': 'koredocs_sheet_cells_write',
                'use_when': 'Modify specific A1-addressed cells in an existing sheet.',
                'required_args': ['id', 'cells'],
                'verify_with': 'koredocs_sheet_range_read.',
            },
        ],
        'schema': {
            'type': 'object',
            'required': ['version', 'meta', 'cols', 'rows', 'cells'],
            'properties': {
                'version': {'type': 'integer', 'const': 1},
                'meta': {
                    'type': 'object',
                    'properties': {
                        'title': {'type': 'string'},
                        'created': {'type': 'string'},
                    },
                },
                'cols': {'type': 'integer', 'default': 26},
                'rows': {'type': 'integer', 'default': 100},
                'cells': {
                    'type': 'object',
                    'additionalProperties': {
                        'type': 'object',
                        'properties': {
                            'value': {'type': ['string', 'number', 'boolean']},
                            'formula': {'type': 'string'},
                            'computed': {},
                            'style': {'type': 'object'},
                        },
                    },
                },
            },
        },
        'example': _koresheet_core._sheet_content('Example Sheet', {'A1': {'value': 'Name'}, 'B1': {'value': 'Score'}}),
    },
    'korediag': {
        'type': 'korediag',
        'extension': '.korediag',
        'content_type': 'application/json',
        'notes': [
            'Content is a JSON object serialized as a string.',
            'Nodes support editable geometric shapes, text, SVG artwork, and waypoints.',
            'Imported SVG nodes retain the original markup in svg.markup rather than a bitmap copy.',
            'Edges reference node ids through from/to and may use compass ports like n, e, s, w.',
        ],
        'schema': {
            'type': 'object',
            'required': ['koreDiag', 'id', 'title', 'settings', 'nodes', 'edges'],
            'properties': {
                'koreDiag': {'type': 'string', 'const': '1.0'},
                'id': {'type': 'string'},
                'title': {'type': 'string'},
                'created': {'type': 'string'},
                'modified': {'type': 'string'},
                'settings': {'type': 'object'},
                'nodes': {'type': 'array', 'items': {'type': 'object'}},
                'edges': {'type': 'array', 'items': {'type': 'object'}},
            },
        },
        'example': _korediag_mcp._diag_content('Example Diagram'),
    },
}

# ── Re-exports for server.py compatibility ─────────────────────────────────

from ..documents.koresheet.document_ops import (  # noqa: E402, F401
    append_sheet_rows,
    get_sheet,
    upsert_sheet_rows,
)
from ..documents.koresheet.range_ops import (  # noqa: E402, F401
    clear_sheet_range,
    read_sheet_range,
    read_sheet_table,
)
from ..documents.koresheet.cell_ops import (  # noqa: E402, F401
    write_sheet_cells,
)
