# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# routes korefile module. This file groups related implementation behind a focused module boundary;
# callers use its types and functions instead of duplicating its local policy or mechanics.
# MARK: FUNCTIONS
# Primary types: KfFolderCreate, KfFolderPatch, KfFilePatch, KfFileCreate, KfFileUpdate, KfMetadataSearch.
# Function inventory:
# - korefile_revision_tokenize: Implements the korefile revision tokenize operation for this module.
# - korefile_revision_tokenize_many: Implements the korefile revision tokenize many operation for this module.
# - register_korefile_routes: Registers korefile routes for this module.
# - kf_list_folders: Implements the kf list folders operation for this module.
# - kf_create_folder: Implements the kf create folder operation for this module.
# - kf_delete_folder: Implements the kf delete folder operation for this module.
# - kf_patch_folder: Implements the kf patch folder operation for this module.
# - kf_list_files: Implements the kf list files operation for this module.
# - kf_get_file: Implements the kf get file operation for this module.
# - kf_create_file: Implements the kf create file operation for this module.
# - kf_update_file: Implements the kf update file operation for this module.
# - kf_patch_file: Implements the kf patch file operation for this module.
# - kf_delete_file: Implements the kf delete file operation for this module.
# - kf_search: Implements the kf search operation for this module.
# - kf_metadata_search: Implements the kf metadata search operation for this module.
# - kf_file_history: Implements the kf file history operation for this module.
# - kf_file_history_revision: Implements the kf file history revision operation for this module.
# - kf_import_fs: Implements the kf import fs operation for this module.
# ====================================================================================================

from __future__ import annotations

from typing import Annotated

from fastapi import HTTPException
from fastapi import Query
from pydantic import BaseModel

from KoreFile import documents as korefile
from .routes_textedit import parse_expected_revision


class KfFolderCreate(BaseModel):
    name: str
    parent_id: int = 1


class KfFolderPatch(BaseModel):
    name: str | None = None
    parent_id: int | None = None
    expected_revision: int | str | None = None


class KfFilePatch(BaseModel):
    name: str | None = None
    folder_id: int | None = None
    expected_revision: int | str | None = None


class KfFileCreate(BaseModel):
    folder_id: int
    name: str
    content: str
    metadata: dict | None = None


class KfFileUpdate(BaseModel):
    content: str | None = None
    metadata: dict | None = None
    metadata_patch: dict | None = None
    expected_revision: int | str | None = None


class KfCopyItem(BaseModel):
    id: int
    expected_revision: int | str | None = None


class KfCopyRequest(BaseModel):
    items: list[KfCopyItem]
    destination_folder_id: int


class KfMetadataSearch(BaseModel):
    metadata_filter: dict
    type: str | None = None
    folder_path: str | None = None
    limit: int = 20


def korefile_revision_tokenize(file_row: dict | None) -> dict | None:
    if file_row is None:
        return None
    row = dict(file_row)
    if 'revision' in row:
        row['revision'] = None if row.get('revision') is None else str(row.get('revision'))
    return row


def korefile_revision_tokenize_many(rows: list[dict]) -> list[dict]:
    return [korefile_revision_tokenize(row) or row for row in rows]


def register_korefile_routes(app, *, data_dir) -> None:
    @app.get('/api/folders', summary='List all folders (flat, ordered by path)')
    def kf_list_folders():
        return korefile_revision_tokenize_many(korefile.list_folders())

    @app.post('/api/folders/copy', summary='Copy folders and their contents')
    def kf_copy_folders(body: KfCopyRequest):
        if not body.items:
            raise HTTPException(status_code=400, detail='Select at least one folder to copy')
        copied = []
        failed = []
        for item in body.items:
            try:
                copied.append(korefile_revision_tokenize(korefile.copy_folder(
                    item.id,
                    body.destination_folder_id,
                    expected_revision=parse_expected_revision(item.expected_revision),
                )))
            except Exception as exc:
                failed.append({'id': item.id, 'error': str(exc)})
        return {'copied': copied, 'failed': failed}

    @app.post('/api/folders', status_code=201, summary='Create a folder')
    def kf_create_folder(body: KfFolderCreate):
        try:
            created = korefile.create_folder(body.name, body.parent_id)
            return korefile_revision_tokenize(created)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            if 'UNIQUE' in str(exc):
                raise HTTPException(status_code=409, detail='A folder with that name already exists here')
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete('/api/folders/{folder_id}', summary='Delete a folder')
    def kf_delete_folder(
        folder_id: int,
        expected_revision: Annotated[int | str | None, Query()] = None,
        recursive: Annotated[bool, Query()] = False,
    ):
        try:
            if not korefile.delete_folder(
                folder_id,
                expected_revision=parse_expected_revision(expected_revision),
                recursive=recursive,
            ):
                raise HTTPException(status_code=404, detail='Folder not found')
        except HTTPException:
            raise
        except korefile.ConflictError:
            raise HTTPException(status_code=409, detail='Folder changed in the background; refresh and try again.')
        except Exception as exc:
            detail = str(exc)
            if 'FOREIGN KEY constraint failed' in detail:
                detail = 'Folder is not empty. Confirm recursive delete or move its files and sub-folders first.'
            raise HTTPException(status_code=409, detail=detail)
        return {'ok': True}

    @app.patch('/api/folders/{folder_id}', summary='Rename or move a folder')
    def kf_patch_folder(folder_id: int, body: KfFolderPatch):
        if body.name is None and body.parent_id is None:
            raise HTTPException(status_code=400, detail='Provide name and/or parent_id')
        try:
            result = None
            expected_revision = parse_expected_revision(body.expected_revision)
            if body.name is not None:
                result = korefile.rename_folder(folder_id, body.name, expected_revision=expected_revision)
                expected_revision = result['revision'] if result else expected_revision
            if body.parent_id is not None:
                result = korefile.move_folder(folder_id, body.parent_id, expected_revision=expected_revision)
            return korefile_revision_tokenize(result)
        except korefile.ConflictError:
            raise HTTPException(status_code=409, detail='Folder changed in the background; refresh and try again.')
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            if 'UNIQUE' in str(exc):
                raise HTTPException(status_code=409, detail='A folder with that name already exists here')
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get('/api/files', summary='List files (metadata only)')
    def kf_list_files(
        folder_id: Annotated[int | None, Query()] = None,
        folder_path: Annotated[str | None, Query()] = None,
        type: Annotated[str | None, Query()] = None,
        name: Annotated[str | None, Query()] = None,
        limit: Annotated[int | None, Query(ge=1, le=500)] = None,
    ):
        rows = korefile.list_files(folder_id=folder_id, folder_path=folder_path, ext=type, name=name, limit=limit)
        return korefile_revision_tokenize_many(rows)

    @app.get('/api/files/{file_id}', summary='Get a file with full content')
    def kf_get_file(file_id: int, include_content: Annotated[bool, Query()] = True):
        file_row = korefile.get_file(file_id, include_content=include_content)
        if file_row is None:
            raise HTTPException(status_code=404, detail='File not found')
        return korefile_revision_tokenize(file_row)

    @app.post('/api/files', status_code=201, summary='Create a file')
    def kf_create_file(body: KfFileCreate):
        try:
            created = korefile.create_file(body.folder_id, body.name, body.content, body.metadata)
            return korefile_revision_tokenize(created)
        except Exception as exc:
            if 'UNIQUE' in str(exc):
                raise HTTPException(status_code=409, detail='A file with that name already exists in this folder')
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post('/api/files/copy', summary='Copy files')
    def kf_copy_files(body: KfCopyRequest):
        if not body.items:
            raise HTTPException(status_code=400, detail='Select at least one file to copy')
        copied = []
        failed = []
        for item in body.items:
            try:
                copied.append(korefile_revision_tokenize(korefile.copy_file(
                    item.id,
                    body.destination_folder_id,
                    expected_revision=parse_expected_revision(item.expected_revision),
                )))
            except Exception as exc:
                failed.append({'id': item.id, 'error': str(exc)})
        return {'copied': copied, 'failed': failed}

    @app.put('/api/files/{file_id}', summary='Update a file')
    def kf_update_file(file_id: int, body: KfFileUpdate):
        try:
            updated = korefile.update_file(
                file_id,
                body.content,
                body.metadata,
                body.metadata_patch,
                parse_expected_revision(body.expected_revision),
            )
            if updated is None:
                raise HTTPException(status_code=404, detail='File not found')
            return korefile_revision_tokenize(updated)
        except korefile.ConflictError:
            raise HTTPException(status_code=409, detail='File changed in the background; refreshing to the latest version.')

    @app.patch('/api/files/{file_id}', summary='Rename or move a file')
    def kf_patch_file(file_id: int, body: KfFilePatch):
        if body.name is None and body.folder_id is None:
            raise HTTPException(status_code=400, detail='Provide name and/or folder_id')
        try:
            result = None
            expected_revision = parse_expected_revision(body.expected_revision)
            if body.name is not None:
                result = korefile.rename_file(file_id, body.name, expected_revision=expected_revision)
                if result is None:
                    raise HTTPException(status_code=404, detail='File not found')
                expected_revision = result['revision']
            if body.folder_id is not None:
                result = korefile.move_file(file_id, body.folder_id, expected_revision=expected_revision)
                if result is None:
                    raise HTTPException(status_code=404, detail='File not found')
            return korefile_revision_tokenize(result)
        except HTTPException:
            raise
        except korefile.ConflictError:
            raise HTTPException(status_code=409, detail='File changed in the background; refresh and try again.')
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            if 'UNIQUE' in str(exc):
                raise HTTPException(status_code=409, detail='A file with that name already exists in this folder')
            raise HTTPException(status_code=400, detail=str(exc))

    @app.delete('/api/files/{file_id}', summary='Delete a file')
    def kf_delete_file(file_id: int, expected_revision: Annotated[int | str | None, Query()] = None):
        try:
            if not korefile.delete_file(file_id, expected_revision=parse_expected_revision(expected_revision)):
                raise HTTPException(status_code=404, detail='File not found')
        except HTTPException:
            raise
        except korefile.ConflictError:
            raise HTTPException(status_code=409, detail='File changed in the background; refresh and try again.')
        return {'ok': True}

    @app.get('/api/search', summary='Full-text search across all KoreFile documents')
    def kf_search(
        q: str,
        type: Annotated[str | None, Query()] = None,
        folder_path: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 20,
    ):
        try:
            return korefile.search(q, ext=type, folder_path=folder_path, limit=limit)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post('/api/search/metadata', summary='Structured metadata search across KoreFile documents')
    def kf_metadata_search(body: KfMetadataSearch):
        try:
            return korefile.search_metadata(
                body.metadata_filter,
                ext=body.type,
                folder_path=body.folder_path,
                limit=body.limit,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get('/api/files/{file_id}/history', summary='List immutable file revisions')
    def kf_file_history(file_id: int, limit: Annotated[int, Query(ge=1, le=200)] = 50):
        try:
            return korefile.list_history(file_id, limit)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get('/api/files/{file_id}/history/{revision}', summary='Get an immutable file revision')
    def kf_file_history_revision(file_id: int, revision: str):
        try:
            return korefile.get_history_revision(file_id, revision)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post('/api/import-fs', summary='Import flat-FS files into KoreFile DB')
    def kf_import_fs():
        return korefile.import_from_fs(data_dir)
