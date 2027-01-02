"""Conversation bindings and presentation for the shared KoreFile operations."""
import json
from functools import wraps

from KoreFile import Workspace
from KoreFile.tools import TOOLS
from sessions.tool_state import get_file_cwd, set_file_cwd


def _workspace():
    return Workspace.production("/" + get_file_cwd().strip("/"))


def _tool(function):
    """Expose the same contract to schema generation and direct skill invocations."""
    spec = TOOLS[function.__name__]

    @wraps(function)
    def invoke(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (OSError, ValueError, RuntimeError) as error:
            return f"Error: {error}"

    invoke.__doc__ = spec.purpose
    invoke.tool_parameters = spec.parameters
    return invoke


@_tool
def file_write(path: str, content: str) -> str:
    target = _workspace().write_text(path, str(content), ensure_trailing_newline=True)
    return f"Wrote {target}"


@_tool
def file_append(path: str, content: str) -> str:
    target = _workspace().append_text(path, str(content), ensure_trailing_newline=True)
    return f"Appended {target}"


@_tool
def file_read(path: str, max_chars: int = 8000) -> str:
    files = _workspace()
    try:
        limit = int(max_chars)
    except (ValueError, TypeError):
        limit = 8000
    try:
        return files.read_text(path, max_chars=limit)
    except FileNotFoundError:
        return f"File not found: {files.absolute(path)}"


@_tool
def file_pwd() -> str:
    return _workspace().cwd


@_tool
def file_cd(path: str) -> str:
    files = _workspace()
    try:
        directory = files.chdir(path or "/")
    except NotADirectoryError:
        return f"Directory not found: {files.absolute(path)}"
    set_file_cwd(directory.lstrip("/"))
    return f"Current directory: {directory}"


@_tool
def file_ls(path: str = "") -> str:
    files  = _workspace()
    folder = files.absolute(path or ".")
    if not files.is_dir(folder):
        return f"Directory not found: {folder}"
    entries, total = files.list(folder, limit=200)
    if not entries:
        return f"Empty directory: {folder}"
    if total > len(entries):
        entries.append("[truncated: 200 entries shown]")
    return "\n".join(entries)


@_tool
def folder_ls(path: str = "", include_hidden: bool = True, offset: int = 0, limit: int = 100) -> str:
    files  = _workspace()
    folder = files.absolute(path or ".")
    if not files.is_dir(folder):
        return f"Directory not found: {folder}"
    try:
        offset = max(0, int(offset))
    except (ValueError, TypeError):
        offset = 0
    try:
        limit = min(200, max(1, int(limit)))
    except (ValueError, TypeError):
        limit = 100
    page, total = files.list(folder, folders_only=True, include_hidden=include_hidden, offset=offset, limit=limit)
    if not total:
        return f"No subfolders in {folder}."
    if not page:
        return f"No subfolders at offset {offset}; {total} subfolder(s) are available."
    end = offset + len(page)
    lines = [f"Subfolders in {folder} ({total} total; showing {offset + 1}-{end}):", *page]
    if end < total:
        lines.append(f"More subfolders are available: call folder_ls(path={path!r}, offset={end}, limit={limit}, include_hidden={include_hidden!r}).")
    return "\n".join(lines)


def _find(keywords, search_root, folders):
    if isinstance(keywords, str):
        try:
            parsed = json.loads(keywords)
        except json.JSONDecodeError:
            parsed = None
        keywords = parsed if isinstance(parsed, list) else [keywords]
    words = [str(k).strip() for k in keywords or [] if str(k).strip()]
    if not search_root and len(words) == 1 and "/" in words[0].replace("\\", "/"):
        search_root = words.pop()
    matches = _workspace().find(path=search_root or ".", keywords=words, folders=folders)
    return "\n".join(matches) or ("No folders found." if folders else "No files found.")


@_tool
def file_find(keywords: list[str], search_root: str = "") -> str:
    return _find(keywords, search_root, False)


@_tool
def folder_find(keywords: list[str], search_root: str = "") -> str:
    return _find(keywords, search_root, True)


@_tool
def folder_create(path: str) -> str:
    files = _workspace()
    existed = files.is_dir(path)
    target = files.mkdir(path)
    return f"Folder already exists: {target}" if existed else f"Created folder: {target}"


@_tool
def folder_exists(path: str) -> str:
    return "yes" if _workspace().is_dir(path) else "no"


@_tool
def file_write_from_working_data(working_data_name: str, path: str) -> str:
    from working_data import get_working_data_value

    content = get_working_data_value(working_data_name)
    if content is None:
        return f"Error: Working Data item {working_data_name!r} does not exist"
    target = _workspace().write_text(path, content)
    return f"Wrote {target} ({len(content):,} chars from Working Data item {working_data_name!r})"
