# FileAccess Skill

## Purpose
Use only when the user explicitly requests a file or directory operation, such as reading a named file, writing a file or listing a folder. Searching indexed content or downloaded articles uses the collection's own service, not workspace files.

## Paths
The absolute root `/` is the top of `datauser`. Every conversation starts there. A leading slash always starts at that root. Bare paths start in the current directory. Legacy prefixes such as `data/...`, `datauser/...`, and `KoreDocs/...` are accepted for compatibility.

## Path safety
Treat the user-supplied path as exact. If a file operation reports that it escapes `datauser/`, explicitly report the rejection. Do not remove path segments, substitute a safe destination, or claim the operation succeeded unless the user explicitly requests an alternative path.

## Interface
- Module: `KoreAgent2/app/system_skills/FileAccess/file_access_skill.py`
- Functions:
  - `file_write(path: str, content: str)`
  - `file_append(path: str, content: str)`
  - `file_read(path: str, max_chars: int = 8000)`
  - `file_pwd()`
  - `file_cd(path: str)`
  - `file_ls(path: str = "")`
  - `folder_ls(path: str = "", include_hidden: bool = True, offset: int = 0, limit: int = 100)`
  - `file_write_from_working_data(working_data_name: str, path: str)`
  - `file_find(keywords: list[str], search_root: str = "")`
  - `folder_find(keywords: list[str], search_root: str = "")`
  - `folder_create(path: str)`
  - `folder_exists(path: str)`

## Parameters

### `file_write_from_working_data(working_data_name, path)`
- `working_data_name` *(required)* - Working Data item holding the content to write, e.g. `"_wd_r5_fetch_page_text"`. Reads the stored value directly without requiring a separate `working_data_get` call.
- `path` *(required)* - destination path; same resolution rules as `file_write`.

Use this when large content was auto-saved to Working Data (e.g. a web page fetch that was truncated in the tool message). Avoids putting large content into tool call arguments where JSON encoding can fail.

### `folder_create(path)`
- `path` *(required)* - Directory to create. Use /reports for the workspace root or reports for the current directory. Creates all missing parent directories. Safe to call if the folder already exists.

### `folder_exists(path)`
- `path` *(required)* - Directory to check. Use /inbox for the inbox at the workspace root, or inbox for the current directory.
- Returns `"yes"` or `"no"` so the model can branch on the result.

### `file_write(path, content)`
- `path` *(required)* - Use /x.txt at the workspace root or x.txt in the current directory.
- `content` *(required)* - content to write. Overwrites the file if it exists. Supports `{working_data:key}` token substitution.

### `file_append(path, content)`
- `path` *(required)* - same path rules as `file_write`.
- `content` *(required)* - content to append. A newline is added automatically if missing. Supports `{working_data:key}` token substitution.

### `file_read(path, max_chars = 8000)`
- `path` *(required)* - same path rules as `file_write`.
- `max_chars` *(optional, default 8000)* - maximum characters to return; content is truncated with `[truncated]` if exceeded.

### `file_cd(path)`
- `path` *(required)* - Directory to enter. Use / for the workspace root, /reports for a root folder, or reports for a child.

### `file_ls(path = "")`
- `path` *(optional)* - Directory to list. Use / for the workspace root or leave empty for the current directory.

### `folder_ls(path = "", include_hidden = True, offset = 0, limit = 100)`
- `path` *(optional)* - Directory to list. Use / for the workspace root or leave empty for the current directory.

### Navigation

- Every conversation starts in `/`. Its current directory is persisted with the conversation, so it survives page navigation and service restart.
- `file_cd(path)` changes the current directory. Relative paths are resolved from the current directory; `..` moves up, but cannot escape `datauser/`.
- `file_ls()` lists only the immediate files and folders in the current directory. Pass a path to list another directory without changing the current directory.
- `folder_ls()` lists all immediate subfolders only. It returns the total folder count, including dot-prefixed folders, so “all subfolders” is literal. Use it when the user asks to list subfolders; do not infer them from a mixed `file_ls()` result.
- Use `offset` and `limit` with `folder_ls()` when its response says more folders are available. Pass `include_hidden=False` only when visible folders were explicitly requested.
- `file_pwd()` reports the current directory.
- After `file_cd("reports")`, bare paths in `file_read`, `file_write`, `file_append`, `folder_create`, and `folder_exists` resolve beneath `/reports/`. An absolute path such as `/inbox` still points to the top-level inbox.

### `file_find(keywords, search_root = "")`
- `keywords` *(required)* - list of case-insensitive fragments that must ALL appear in the file name, e.g. `["pulse", "2026"]`.
- `search_root` *(optional, default "")* - Directory to search. Use / for the workspace root or leave empty for the current directory.
- For a request to list immediate files and folders in the local directory, use `file_ls()`. `file_find([])` remains a recursive search beneath the current directory.
- To list every file below a directory, call `file_find([], "/reports")`; do not put the directory path in `keywords`.

### `folder_find(keywords, search_root = "")`
- `keywords` *(required)* - list of case-insensitive fragments that must ALL appear in the folder name.
- `search_root` *(optional, default "")* - Directory to search. Use / for the workspace root or leave empty for the current directory.
- This is recursive search. To list only the immediate subfolders of one directory, use `folder_ls()` instead.

## Output
- `file_write(...)` - returns `"Wrote /filename.txt"` on success, or `"Error: ..."` on failure.
- `file_append(...)` - returns `"Appended /filename.txt"` on success, or `"Error: ..."` on failure.
- `file_read(...)` - returns the file content as a string, or `"File not found: ..."` if the file does not exist.
- `file_find(...)` - returns a newline-separated list of matching absolute workspace paths, or a `"No files found..."` message.
- `folder_ls(...)` - returns all immediate subfolders, a total count, and a next-page instruction when needed.
- `folder_find(...)` - returns a newline-separated list of matching absolute workspace paths, or a `"No folders found..."` message.
- `file_write_from_working_data(...)` - writes content from a named Working Data item.
- `folder_create(...)` - returns `"Created folder: path"` or `"Folder already exists: path"`, or `"Error: ..."` on failure.
- `folder_exists(...)` - returns `"yes"` or `"no"`.

## KoreDocs relationship
FileAccess is the canonical navigation and raw read/write layer for the shared `datauser/` tree. Use it for generic text and file operations, including `.txt`, `.csv`, logs, and simple exports.

KoreDocs lives on top of that same tree. Its service and MCP tools should be treated as typed overlays on the same files and folders, not as a separate storage system.

Use KoreDocs tools when you need document-aware or spreadsheet-aware behavior such as:
- creating or editing structured `.koredoc`, `.koresheet`, or `.korediag` content semantically
- working with KoreDocs file ids or folder ids
- reading and updating sheets or document sections through typed operations

## Working Data Integration
The `content` argument of `file_write` and `file_append` supports `{working_data:key}` token substitution.
This means you can park a large result with `working_data_save`, then write it to disk without a separate read call.

- `file_write("exports/result.txt", "{working_data:searchresult}")` - writes the stored value directly
- `file_append("logs/run.log", "{working_data:codeoutput}")` - appends the stored value directly

## Examples
- `file_write("notes/meeting.txt", "Discuss project timeline")` - creates or overwrites the file
  - Returns: `"Wrote /notes/meeting.txt"`
- `file_append("logs/run.log", "new entry")` - appends a line
  - Returns: `"Appended /logs/run.log"`
- `file_read(path="logs/run.log")` - returns full content up to 8000 chars
- `file_find(["pulse"], "RadarData")` - find files with "pulse" in the name under the RadarData subtree
  - Returns: `"/RadarData/pulse_log.csv\n/RadarData/sys_pulse.csv"`
- `file_find(["test", "2026"])` - find files whose name contains both fragments
- `file_find([], "/test_file_access")` - list all files below that directory
- `folder_ls("/")` - list immediate visible subfolders with a count
- `folder_find(["2026-03"])` - find folders containing "2026-03" in the name
