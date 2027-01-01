"""Persistent-task tool journal. Tool calls outside operation_scope pass straight through."""
import hashlib
import json
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from KoreCommon.datauser_fs import datauser_relative_path, resolve_datauser_path
from sessions.runtime import bind_session


_scope: ContextVar[tuple[Any, dict, str] | None] = ContextVar("persistent_operation", default=None)
_WRITES = {"file_write", "file_write_from_working_data", "file_append"}
_EXTERNAL = re.compile(
    r"(?:^|_)(?:send|resend|publish|deliver|post|notify|broadcast|schedule_enable|enable_schedule|cron_enable|cron_run)(?:_|$)",
    re.I,
)
_REVIEW = "Delivery uncertain. Check the provider receipt before proceeding; automatic resend is disabled."


def init_operations(db):
    db.execute("""CREATE TABLE IF NOT EXISTS task_operations(
        id INTEGER PRIMARY KEY, task TEXT, run INTEGER, tool TEXT, fingerprint TEXT,
        status TEXT, reference TEXT, summary TEXT, at REAL, expected TEXT, external INTEGER,
        receipt TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS operation_run ON task_operations(task,run,id)")
    db.execute("CREATE INDEX IF NOT EXISTS operation_item ON task_operations(task,run,fingerprint)")
    db.execute("""CREATE TABLE IF NOT EXISTS task_working_data(
        task TEXT, session TEXT, payload TEXT, PRIMARY KEY(task,session))""")
    # At service startup no previous process can finish its outstanding intents.
    for key, run in db.execute("SELECT DISTINCT task,run FROM task_operations WHERE status='pending'").fetchall():
        _reconcile(db, key, run)


def delete_operations(db, key):
    db.execute("DELETE FROM task_operations WHERE task=?", (key,))
    db.execute("DELETE FROM task_working_data WHERE task=?", (key,))


def _key(task):
    return task["id"], task.get("run_number", 1)


def read_operations(db, task):
    rows = db.execute("""SELECT id,tool,status,reference,summary,at,fingerprint,expected
                         FROM task_operations WHERE task=? AND run=? ORDER BY id DESC""", _key(task))
    result = []
    checked = set()
    for number, tool, status, ref, summary, at, fingerprint, expected in rows:
        item = dict(id=number, tool=tool, status=status, reference=ref, summary=summary,
                    at=at, fingerprint=fingerprint)
        # Only the latest confirmed version can be evidence of a current output.
        if expected and status == "completed" and ref not in checked:
            checked.add(ref)
            if _matches(ref, expected):
                item["path"] = ref
            else:
                item.update(status="failed", summary=f"Output changed or missing: {ref}")
        result.append(item)
    result.reverse()
    return result


def attach_operations(db, task):
    task["operations"] = read_operations(db, task)
    task["outputs"] = [op["path"] for op in task["operations"] if "path" in op]


def _matches(ref, expected):
    try:
        path = resolve_datauser_path(ref)
        return path.is_file() and _file_hash(path).hexdigest() == expected
    except (OSError, ValueError):
        return False


def _file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest


def _finish(db, number, key, at, tool, status, summary, receipt=None):
    db.execute("UPDATE task_operations SET status=?,summary=?,at=?,receipt=? WHERE id=?",
               (status, summary, at, json.dumps(receipt) if receipt else None, number))
    db.execute("INSERT INTO events(task,at,event,message) VALUES(?,?,?,?)",
               (key, at, "Operation", f"{tool} {status}: {summary}"))


def _reconcile(db, key, run):
    rows = db.execute("""SELECT id,tool,reference,expected,external,at FROM task_operations
                         WHERE task=? AND run=? AND status='pending'""", (key, run)).fetchall()
    for number, tool, ref, expected, external, at in rows:
        if external:
            status, summary = "uncertain", _REVIEW
        elif expected and _matches(ref, expected):
            status, summary = "completed", f"Verified {ref} after interruption"
        elif tool == "file_append":
            status, summary = "uncertain", f"Review interrupted append to {ref} before continuing."
        else:
            status, summary = "failed", "Interrupted before confirmation"
        _finish(db, number, key, at, tool, status, summary)


@contextmanager
def operation_scope(store, task):
    """Enter inside the queue runner thread, not the scheduling thread."""
    from persistent_tasks import task_session_id
    from working_data import hydrate_working_data

    session = task_session_id(task)
    with store.connect(True) as db:
        _reconcile(db, *_key(task))
        attach_operations(db, task)
        saved = db.execute("SELECT payload FROM task_working_data WHERE task=? AND session=?",
                           (task["id"], session)).fetchone()
    with bind_session(session):
        if saved:
            hydrate_working_data(json.loads(saved[0]), session)
        token = _scope.set((store, task, session))
        try:
            yield
        finally:
            _scope.reset(token)


def _save_data(db, task, session):
    from working_data import build_persisted_working_data_payload

    payload = build_persisted_working_data_payload(session)
    db.execute("INSERT OR REPLACE INTO task_working_data VALUES(?,?,?)",
               (task["id"], session, json.dumps(payload, default=str)))


def save_routed_collection():
    """Auto-routing runs in the tool loop after raw skill dispatch."""
    scope = _scope.get()
    if scope:
        store, task, session = scope
        with store.connect(True) as db:
            _save_data(db, task, session)


def _file_intent(tool, arguments):
    from system_skills.FileAccess.file_access_skill import _resolve_file_path
    from working_data import working_data_get

    if not isinstance(arguments.get("path"), str) or not arguments["path"].strip():
        raise ValueError("A file path is required")
    path = _resolve_file_path(arguments["path"])
    if tool == "file_write_from_working_data":
        if not isinstance(arguments.get("working_data_name"), str) or not arguments["working_data_name"].strip():
            raise ValueError("A Working Data name is required")
        text = working_data_get(arguments["working_data_name"])
    else:
        if not isinstance(arguments.get("content"), str):
            raise ValueError("Text content is required")
        text = arguments["content"]
        if not text.endswith("\n"):
            text += "\n"
    # Match write_text_file's platform text translation, including append's existing prefix.
    content = text.replace("\n", os.linesep).encode("utf-8")
    digest = _file_hash(path) if tool == "file_append" and path.is_file() else hashlib.sha256()
    digest.update(content)
    return datauser_relative_path(path), digest.hexdigest(), hashlib.sha256(content).hexdigest()


def _confirmed(result):
    if not isinstance(result, dict):
        return False
    receipt = result.get("message_id") or result.get("receipt") or result.get("delivery_id")
    return isinstance(receipt, str) and bool(receipt.strip()) and (
        result.get("published") is True or result.get("sent") is True
        or result.get("reason") == "This exact HTML body was already published."
    )


def _summary(result):
    if isinstance(result, dict):
        for field in ("records", "items", "results", "articles"):
            if isinstance(result.get(field), list):
                return f"{len(result[field])} {field}"
        return f"{len(result)} fields returned"
    if isinstance(result, list):
        return f"{len(result)} records"
    return f"{len(str(result))} characters returned"


def invoke_operation(tool, arguments, invoke, is_error):
    """Run after catalog checks and token substitution; commit intent before calling the skill."""
    scope = _scope.get()
    if not scope:
        return invoke()
    store, task, session = scope
    key, run = _key(task)
    external = bool(_EXTERNAL.search(tool))
    ref = str(arguments.get("name") or arguments.get("working_data_name") or tool)[:240]
    expected = ""
    identity = arguments
    denial = ""
    if tool in _WRITES:
        try:
            ref, expected, content_hash = _file_intent(tool, arguments)
            identity = [ref, content_hash]
        except (KeyError, OSError, TypeError, ValueError) as exc:
            denial = f"Invalid file request: {exc}"
    fingerprint = hashlib.sha256(json.dumps([tool, identity], sort_keys=True, default=str).encode()).hexdigest()
    with store.connect(True) as db:
        if external:
            previous = db.execute("""SELECT status,fingerprint,receipt FROM task_operations
                                     WHERE task=? AND external=1 AND status!='failed'
                                     ORDER BY id DESC LIMIT 1""", (key,)).fetchone()
            if previous:
                status, prior, receipt = previous
                if status == "completed" and prior == fingerprint and receipt:
                    return json.loads(receipt)
                denial = _REVIEW if status != "completed" else "Delivery already confirmed. Do not send again."
            elif f"approve: {tool}" not in str(task.get("note", "")).splitlines():
                denial = f"Explicit permission required. Add a standalone instruction: approve: {tool}"
        elif expected:
            previous = db.execute("""SELECT status,expected FROM task_operations
                                     WHERE task=? AND run=? AND fingerprint=? AND status!='failed'
                                     ORDER BY id DESC LIMIT 1""", (key, run, fingerprint)).fetchone()
            if previous:
                if previous[0] == "completed" and _matches(ref, previous[1]):
                    return f"Verified existing output: {ref}"
                if tool == "file_append":
                    denial = f"Review previous append to {ref}; file changed. Do not append again."
        number = db.execute("""INSERT INTO task_operations
            (task,run,tool,fingerprint,status,reference,summary,at,expected,external)
            VALUES(?,?,?,?,'pending',?,'Awaiting confirmation',?,?,?)""",
            (key, run, tool, fingerprint, ref, store.clock(), expected, external)).lastrowid
        if not denial:
            db.execute("INSERT INTO events(task,at,event,message) VALUES(?,?,?,?)",
                       (key, store.clock(), "Tool started", f"{tool}: {ref}"))
        if denial:
            status = "uncertain" if denial == _REVIEW else "failed"
            _finish(db, number, key, store.clock(), tool, status, denial)
            attach_operations(db, task)
    if denial:
        return "Error: " + denial

    status, summary, receipt = "failed", "Tool execution failed", None
    try:
        result = invoke()
        if is_error(result):
            summary = str(result)[:240] if not external else _REVIEW
        elif external:
            if (tool == "cron_run" and isinstance(result, dict) and result.get("queued") is True
                    and result.get("name") == arguments.get("name")):
                receipt = result
                status, summary = "completed", f"Queued trigger: {ref}"
            elif _confirmed(result):
                receipt = result
                status, summary = "completed", f"Confirmed delivery: {result.get('message_id') or result.get('receipt') or result.get('delivery_id')}"
        elif expected:
            if _matches(ref, expected):
                status, summary = "completed", f"Verified {ref}"
            else:
                summary = f"Could not verify {ref}"
                return "Error: " + summary
        else:
            status, summary = "completed", _summary(result)
        if external and not receipt:
            return "Error: " + _REVIEW
        return result
    finally:
        if external and not receipt:
            status, summary = "uncertain", _REVIEW
        elif tool == "file_append" and status != "completed":
            status, summary = "uncertain", f"Review interrupted append to {ref} before continuing."
        with store.connect(True) as db:
            _finish(db, number, key, store.clock(), tool, status, summary, receipt)
            if tool.startswith("working_data_") and status == "completed":
                _save_data(db, task, session)
            attach_operations(db, task)
