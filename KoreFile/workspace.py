"""User filesystem API. Each caller owns its current directory, never process cwd."""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath

from . import filesystem as fs
from .mutations import lock_path, mutation


class Workspace:
    def __init__(self, root: Path, cwd: str = "/"):
        self.root = fs.ensure_datauser_root(root)
        self.cwd  = "/"
        if cwd and cwd != "/":
            self.cwd = self.absolute(cwd)

    @classmethod
    def production(cls, cwd="/"):
        return cls(fs.get_datauser_root(), cwd)

    @classmethod
    @contextmanager
    def temporary(cls):
        with tempfile.TemporaryDirectory(prefix="KoreFile-") as directory:
            workspace = cls(Path(directory) / "datauser")
            try:
                yield workspace
            finally:
                lock_path(workspace.root).unlink(missing_ok=True)

    def resolve(self, path: str | Path) -> Path:
        """Return a checked native path for an adapter that needs one."""
        if isinstance(path, Path) and path.is_absolute():
            return fs.resolve_datauser_path(path, root_dir=self.root)
        raw = fs.sanitize_input_path(path)
        prefix = raw.removeprefix("./").partition("/")[0]
        rooted = raw.startswith("/") or prefix in {"data", "datauser"} or prefix.lower() == "koredocs"
        if not rooted and not PureWindowsPath(raw).drive:
            raw = self.cwd.rstrip("/") + "/" + raw
        return fs.resolve_datauser_path(raw, root_dir=self.root)

    def absolute(self, path=".") -> str:
        return fs.display_datauser_path(self.resolve(path), root_dir=self.root)

    def chdir(self, path):
        directory = self.resolve(path)
        if not directory.is_dir():
            raise NotADirectoryError(self.absolute(directory))
        self.cwd = self.absolute(directory)
        return self.cwd

    def exists(self, path):
        return self.resolve(path).exists()

    def is_dir(self, path):
        return self.resolve(path).is_dir()

    def is_file(self, path):
        return self.resolve(path).is_file()

    def mkdir(self, path):
        return self.absolute(fs.create_folder(self.resolve(path), root_dir=self.root))

    def list(self, path=".", *, folders_only=False, include_hidden=True, offset=0, limit=None):
        """Return absolute names, directories first, and the total before pagination."""
        base = self.resolve(path)
        items = [(entry.is_dir(), entry.name) for entry in fs.entries(base, False)
                 if include_hidden or not entry.name.startswith(".")]
        if folders_only:
            items = [pair for pair in items if pair[0]]
        items.sort(key=lambda pair: (not pair[0], pair[1].casefold()))
        prefix = self.absolute(base).rstrip("/") + "/"
        page = items[offset:None if limit is None else offset + limit]
        return [prefix + name + ("/" if directory else "") for directory, name in page], len(items)

    def find(self, pattern="*", *, path=".", keywords=(), folders=False, recursive=True):
        base = self.resolve(path)
        pattern = str(pattern).replace("\\", "/")
        if ".." in pattern.split("/") or PureWindowsPath(pattern).anchor:
            raise fs.DataUserPathError("Search patterns must stay beneath the selected folder")
        words = [s.casefold() for s in keywords if s]
        matches = []
        for item in fs.entries(base, recursive or "/" in pattern):
            if item.is_dir() != folders or not all(s in item.name.casefold() for s in words):
                continue
            relative = item.relative_to(base)
            if "/" in pattern:
                matched = relative.full_match(pattern)
            else:
                matched = relative.match(pattern)
            if matched:
                matches.append("/" + item.relative_to(self.root).as_posix())
        return sorted(matches)

    def read_text(self, path, *, encoding="utf-8", max_chars=None):
        return fs.read_text_file(self.resolve(path), root_dir=self.root, encoding=encoding, max_chars=max_chars)

    def write_text(self, path, content, **options):
        return self.absolute(fs.write_text_file(self.resolve(path), content, root_dir=self.root, **options))

    def append_text(self, path, content, **options):
        return self.write_text(path, content, append=True, **options)

    def read_bytes(self, path):
        return self.resolve(path).read_bytes()

    def write_bytes(self, path, data, *, overwrite=True):
        with mutation(self.root):
            target = self.resolve(path)
            target.parent.mkdir(exist_ok=True, parents=True)
            fs.replace_bytes(target, data, overwrite=overwrite)
            return self.absolute(target)

    def read_json(self, path):
        return json.loads(self.read_text(path, encoding="utf-8-sig"))

    def write_json(self, path, value):
        return self.write_text(path, json.dumps(value, indent=2, ensure_ascii=False))

    def open(self, path, mode="r", encoding="utf-8", **options):
        """Streaming escape hatch. Use write_text/write_bytes for atomic replacement."""
        target = self.resolve(path)
        if any(flag in mode for flag in "wax+"):
            target.parent.mkdir(parents=True, exist_ok=True)
        return target.open(mode, encoding=None if "b" in mode else encoding, **options)

    def stat(self, path, *, digest=False):
        target = self.resolve(path)
        info   = target.stat()
        record = dict(path=self.absolute(target), directory=target.is_dir(), size=info.st_size,
                      modified_ns=info.st_mtime_ns, etag=fs.file_etag(target, root_dir=self.root))
        if digest and target.is_file():
            with target.open("rb") as stream:
                record["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        return record

    def _mutable(self, path, expected_etag):
        target = self.resolve(path)
        if target == self.root:
            raise fs.DataUserPathError("Cannot move or delete the workspace root")
        if expected_etag is not None and (not target.exists() or fs.file_etag(target, root_dir=self.root) != expected_etag):
            raise fs.DataUserConflictError("File changed on disk")
        return target

    def delete(self, path, *, recursive=False, expected_etag=None):
        with mutation(self.root):
            target = self._mutable(path, expected_etag)
            if target.is_dir():
                if recursive:
                    shutil.rmtree(target)
                else:
                    target.rmdir()
            else:
                target.unlink()

    def move(self, source, destination, *, expected_etag=None):
        with mutation(self.root):
            src = self._mutable(source, expected_etag)
            dst = self.resolve(destination)
            if dst.exists() or src in dst.parents:
                raise fs.DataUserConflictError("Destination exists or is inside the source")
            dst.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dst)
            return self.absolute(dst)

    def rename(self, path, name, *, expected_etag=None):
        if not name or name in {".", ".."} or "/" in name or "\\" in name or ":" in name:
            raise fs.DataUserPathError("Expected a single file or directory name")
        return self.move(path, self.resolve(path).with_name(name), expected_etag=expected_etag)

    def copy(self, source, destination):
        with mutation(self.root):
            src = self.resolve(source)
            dst = self.resolve(destination)
            if dst.exists() or src in dst.parents:
                raise fs.DataUserConflictError("Destination exists or is inside the source")
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                def skip_links(folder, names):
                    return [name for name in names if fs.is_link(Path(folder) / name)]
                shutil.copytree(src, dst, ignore=skip_links)
            else:
                shutil.copy2(src, dst)
            return self.absolute(dst)
