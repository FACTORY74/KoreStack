"""Serialize cooperating writers across processes, including the revision check.

Lock files live outside user directories. OS locks are released even when a
worker is killed. Re-entry lets one document operation write multiple records.
"""
import hashlib
import os
import tempfile
import threading
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


_local = threading.local()


def lock_path(root: Path) -> Path:
    key = hashlib.sha256(os.fsencode(os.path.normcase(root.resolve()))).hexdigest()
    return Path(tempfile.gettempdir()) / "KoreFile-locks" / key


@contextmanager
def mutation(root: Path):
    key = lock_path(root)
    held = getattr(_local, "held", set())
    if key in held:
        yield
        return
    key.parent.mkdir(mode=0o700, exist_ok=True)
    with key.open("a+b") as handle:
        if os.name == "nt":
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        _local.held = held | {key}
        try:
            yield
        finally:
            _local.held = held
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def serialized(root_for_call):
    def decorate(operation):
        @wraps(operation)
        def wrapped(*args, **kwargs):
            with mutation(root_for_call(*args, **kwargs)):
                return operation(*args, **kwargs)
        return wrapped
    return decorate
