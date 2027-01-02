# KoreFile

KoreFile is the shared Python library for user files. It runs in each caller's process and requires no service, port or additional packages.

```python
from KoreFile import Workspace

files = Workspace.production()
files.mkdir("/reports")
files.chdir("/reports")
files.write_text("draft.txt", "First draft", overwrite=False)
revision = files.stat("draft.txt")["etag"]
files.write_text("/reports/draft.txt", "Edited draft", expected_etag=revision)
```

- A leading slash starts at the configured `datauser` directory. Bare names use the caller's current directory. Pass a conversation's saved directory to `Workspace.production(cwd)` and save the value returned by `chdir`. Process working directories remain unchanged.
- Older relative prefixes `data/`, `datauser/` and `KoreDocs/` still select the root. Use `/data/` for a literal directory named data.
- Use strings for user paths. Internal adapters may pass native absolute `Path` objects inside the root. Paths escaping the root raise `DataUserPathError`. Recursive discovery skips links and Windows junctions.
- `list` returns a page of absolute names and the total. `find` searches by pattern and optional filename fragments. `stat(digest=True)` includes a SHA-256 digest. Network blocks retain their historical root-relative listing format.
- Whole-file replacements publish a temporary file atomically. Cooperating writers sharing the same OS temporary directory serialise mutations per root. A stale expected revision raises `DataUserConflictError`. Revisions use size and modification time. Streaming writes via `open` and appends do not provide atomic replacement.
- Use `KoreFile.documents` for KoreDocs records, history, metadata and proposals. Raw workspace edits do not create document revisions. The old import paths remain compatibility aliases.
- `KoreFile.tools.TOOLS` describes Agent2 file tools and their isolated lab examples. Use `with Workspace.temporary() as files:` for disposable tests and finish child workers before leaving the context.

The library checks paths for cooperating application code. It provides no OS sandbox for untrusted Python or protection against a separate process swapping directories during access. Suite backups, service configuration and internal run state have separate storage responsibilities.
