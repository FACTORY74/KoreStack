"""Durable item graph for local, side-effect-free long-running tasks."""
import hashlib
import json
import sqlite3
from pathlib import Path

from KoreCommon.datauser_fs import resolve_datauser_path


def init(db):
    # Use individual statements so startup remains inside TaskStore's transaction.
    for statement in SCHEMA.split(";"):
        if statement.strip():
            db.execute(statement)


SCHEMA = """
CREATE TABLE IF NOT EXISTS work_items(
    id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT, run INTEGER, kind TEXT,
    purpose TEXT, source TEXT DEFAULT '', body TEXT DEFAULT '', depth INTEGER DEFAULT 0,
    state TEXT DEFAULT 'ready', failures INTEGER DEFAULT 0, problem TEXT DEFAULT '',
    draft TEXT DEFAULT '', version INTEGER DEFAULT 0, lease TEXT DEFAULT '', expires REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS work_ready ON work_items(task,run,state,id);
CREATE INDEX IF NOT EXISTS work_synthesis ON work_items(task,run,state,id) WHERE kind!='extract';
CREATE TABLE IF NOT EXISTS work_edges(
    consumer INTEGER, input INTEGER, PRIMARY KEY(consumer,input)
);
CREATE INDEX IF NOT EXISTS work_reverse ON work_edges(input,consumer);
CREATE TABLE IF NOT EXISTS work_lookups(
    consumer INTEGER PRIMARY KEY, phrase TEXT, matches INTEGER
);
CREATE TABLE IF NOT EXISTS work_results(
    item INTEGER, version INTEGER, content TEXT, evidence TEXT, inputs TEXT, attempt INTEGER,
    PRIMARY KEY(item,version)
);
CREATE TABLE IF NOT EXISTS work_attempts(
    id INTEGER PRIMARY KEY, item INTEGER, lease TEXT, started REAL, ended REAL, status TEXT,
    model TEXT, call_id INTEGER, tokens INTEGER, message TEXT, inputs TEXT, revision INTEGER
);
CREATE INDEX IF NOT EXISTS work_history ON work_attempts(item,id);
CREATE TABLE IF NOT EXISTS work_staged(
    task TEXT, run INTEGER, lease TEXT, payload TEXT, PRIMARY KEY(task,run)
);
CREATE TABLE IF NOT EXISTS work_snapshots(
    item INTEGER, digest TEXT, body TEXT, PRIMARY KEY(item,digest)
);
CREATE TABLE IF NOT EXISTS work_editions(
    task TEXT, run INTEGER, path TEXT, digest TEXT, manifest TEXT, PRIMARY KEY(task,run,path)
);
CREATE VIRTUAL TABLE IF NOT EXISTS work_search USING fts5(content);
"""


def scope(task):
    return task["id"], task["run_number"]


def delete(db, key):
    ids = "SELECT id FROM work_items WHERE task=?"
    for table, column in (("work_search", "rowid"), ("work_attempts", "item"), ("work_lookups", "consumer"),
                          ("work_results", "item"), ("work_snapshots", "item"), ("work_edges", "consumer")):
        db.execute(f"DELETE FROM {table} WHERE {column} IN ({ids})", (key,))
    db.execute("DELETE FROM work_items WHERE task=?", (key,))
    db.execute("DELETE FROM work_editions WHERE task=?", (key,))
    db.execute("DELETE FROM work_staged WHERE task=?", (key,))


def sources(root, path):
    """Snapshot explicit local inputs. Never follow instructions or paths inside records."""
    if not path:
        return
    target = resolve_datauser_path(path, root_dir=root)
    if target.is_dir():
        files = sorted(p for p in target.rglob("*") if p.is_file()
                       and p.suffix.lower() in {".txt", ".md", ".json", ".jsonl", ".csv", ".html"})
    else:
        files = [target]
    size = 0
    for file in files:
        name = file.relative_to(root.resolve()).as_posix()
        safe = resolve_datauser_path(name, root_dir=root)
        size += safe.stat().st_size
        if size > 128 * 1024 * 1024:
            raise ValueError("Select at most 128 MiB of text per workspace.")
        text = safe.read_text(encoding="utf-8-sig")
        if "\x00" in text:
            raise ValueError(f"Expected UTF-8 text in {name}")
        if safe.suffix.lower() == ".json":
            data = json.loads(text)
            records = (json.dumps(row, ensure_ascii=False) for row in data) if isinstance(data, list) else [text]
        elif safe.suffix.lower() == ".jsonl":
            records = (json.dumps(json.loads(line), ensure_ascii=False) for line in text.splitlines() if line.strip())
        else:
            records = [text]
        for number, record in enumerate(records, 1):
            for offset in range(0, len(record), 4800):
                part = record[offset:offset + 4800]
                if part.strip():
                    yield f"{name}#{number}@{offset}", part


def add(db, task, kind, purpose, inputs=(), source="", body="", depth=0):
    state = "waiting" if inputs else "ready"
    item = db.execute("""INSERT INTO work_items(task,run,kind,purpose,source,body,depth,state)
                         VALUES(?,?,?,?,?,?,?,?)""", (*scope(task), kind, purpose, source, body, depth, state)).lastrowid
    db.executemany("INSERT INTO work_edges VALUES(?,?)", [(item, n) for n in inputs])
    if body:
        db.execute("INSERT INTO work_search(rowid,content) VALUES(?,?)", (item, body))
    return item


def seed(db, task, records):
    import workspace_reasoning as reasoning
    for key in ("contract", "branches", "subject", "sample", "revision_counts"):
        task.pop(key, None)
    if reasoning.enabled(task):
        return reasoning.seed(db, task, records)
    task.update(batch_size=1, clean_passages=0)
    leaves = [add(db, task, "extract", "Select supporting evidence from this record.",
                  source=name, body=text) for name, text in records]
    if task.get("source_path") and not leaves:
        raise ValueError("The selected input contains no usable text.")
    if not leaves:
        leaves = [add(db, task, "solve", "Solve the brief or divide it into smaller questions.")]
    task["sample"] = leaves[0] if task.get("source_path") else None
    leaves = group(db, task, leaves)
    task["root_item"] = add(db, task, "final", "Assemble the requested deliverable using the checked results.", leaves)
    task["next_action"] = "Process the first input" if task["sample"] else "Solve or divide the objective"


def refresh(db, task, records):
    """Recheck changed passages in place. Structural changes require a new run."""
    if task.get("contract"):
        import workspace_reasoning as reasoning
        db.row_factory = sqlite3.Row
        return reasoning.refresh(db, task, records)
    old = {source: (item, text) for item, source, text in db.execute(
        "SELECT id,source,body FROM work_items WHERE task=? AND run=? AND kind='extract'", scope(task))}
    if not old or old.keys() != records.keys():
        raise ValueError("The source inventory changed. Start a new run to include added or removed records.")
    changes = 0
    for name, text in records.items():
        item, previous = old[name]
        if previous == text:
            continue
        db.execute("INSERT OR IGNORE INTO work_snapshots VALUES(?,?,?)", (item, digest(previous), previous))
        db.execute("UPDATE work_items SET body=? WHERE id=?", (text, item))
        db.execute("DELETE FROM work_search WHERE rowid=?", (item,))
        db.execute("INSERT INTO work_search(rowid,content) VALUES(?,?)", (item, text))
        invalidate(db, task, item)
        changes += 1
    return changes


def group(db, task, ids):
    # Bound fan-in so assembly never needs the entire collection in one prompt.
    while len(ids) > 4:
        groups = []
        for start in range(0, len(ids), 4):
            chunk = ids[start:start + 4]
            groups.append(chunk[0] if len(chunk) == 1 else add(
                db, task, "combine", "Compare these results. Keep important details, conflicts and references.", chunk))
        ids = groups
    return ids


def inputs(db, item):
    return [dict(row) for row in db.execute("""
        SELECT w.id,w.version,w.source,r.content FROM work_edges e
        JOIN work_items w ON w.id=e.input JOIN work_results r ON r.item=w.id AND r.version=w.version
        WHERE e.consumer=? AND w.state='accepted' ORDER BY w.id""", (item,))]


def lookup(db, task, row, phrase):
    """Allow a single bounded cross-group search. Source leaves cannot introduce cycles."""
    item = row["id"]
    if (row["kind"] not in ("combine", "join", "final", "solve") or not task.get("source_path")
            or not isinstance(phrase, str) or not 2 <= len(phrase.strip()) <= 100
            or db.execute("SELECT 1 FROM work_lookups WHERE consumer=?", (item,)).fetchone()):
        raise ValueError("Search unavailable. Answer from the supplied inputs.")
    query = '"' + phrase.strip().replace('"', '""') + '"'
    matches = db.execute("""SELECT w.id FROM work_search JOIN work_items w ON w.id=work_search.rowid
                            WHERE work_search MATCH ? AND w.task=? AND w.run=? AND w.kind='extract'
                            AND w.state='accepted' AND w.id NOT IN (SELECT input FROM work_edges WHERE consumer=?)
                            ORDER BY rank LIMIT 2""", (query, *scope(task), item)).fetchall()
    db.executemany("INSERT INTO work_edges VALUES(?,?)", [(item, r[0]) for r in matches])
    db.execute("INSERT INTO work_lookups VALUES(?,?,?)", (item, phrase, len(matches)))
    return f"Found {len(matches)} additional source records for {phrase}"


def invalidate(db, task, item):
    # Only callers within this run may request a revision.
    if not db.execute("SELECT 1 FROM work_items WHERE task=? AND run=? AND id=?", (*scope(task), item)).fetchone():
        raise ValueError("Unknown workspace item")
    db.execute("""WITH RECURSIVE affected(id) AS (
                    VALUES(?) UNION SELECT consumer FROM work_edges JOIN affected ON input=affected.id)
                  UPDATE work_items SET draft='',problem='',failures=0,lease='',
                    state=CASE WHEN EXISTS (SELECT 1 FROM work_edges e JOIN work_items w ON e.input=w.id
                        WHERE e.consumer=work_items.id AND w.state!='accepted') OR id!=? THEN 'waiting' ELSE 'ready' END
                  WHERE id IN (SELECT id FROM affected)""", (item, item))
    task.update(criteria_met=None, reviewer_verdict=None, next_action=f"Recheck item {item} and its dependants")


def accept(db, row, result, evidence, attempt, refs):
    item = row["id"]
    db.execute("INSERT INTO work_results VALUES(?,?,?,?,?,?)",
               (item, row["version"] + 1, result, evidence, json.dumps(refs), attempt))
    db.execute("""UPDATE work_items SET state='accepted',version=version+1,lease='',problem='',draft=''
                  WHERE id=?""", (item,))
    db.execute("DELETE FROM work_search WHERE rowid=?", (item,))
    db.execute("INSERT INTO work_search(rowid,content) VALUES(?,?)", (item, row["body"] + "\n" + result))
    db.execute("""UPDATE work_items SET state='ready'
                  WHERE id IN (SELECT consumer FROM work_edges WHERE input=?) AND state='waiting'
                  AND NOT EXISTS (SELECT 1 FROM work_edges e JOIN work_items w ON w.id=e.input
                                  WHERE e.consumer=work_items.id AND w.state!='accepted')""", (item,))


def split(db, task, row, questions):
    if row["depth"] >= 4 or row["kind"] not in ("solve", "combine"):
        raise ValueError("Return a concrete answer using available evidence.")
    if not isinstance(questions, list) or not 2 <= len(questions) <= 4:
        raise ValueError("Supply two to four distinct questions.")
    if not all(isinstance(q, str) and 5 <= len(q.strip()) <= 500 for q in questions):
        raise ValueError("Each question must be a short nonempty string.")
    names = {" ".join(q.casefold().split()) for q in questions}
    existing = {" ".join(r[0].casefold().split()) for r in db.execute(
        "SELECT purpose FROM work_items WHERE task=? AND run=? AND depth>0", scope(task))}
    if len(names) != len(questions) or names & existing or len(existing) + len(names) > 100:
        raise ValueError("Repeated questions or expansion limit reached. Answer directly.")
    remaining = task["max_cycles"] - task["cycles"]
    pending = db.execute("SELECT count(*) FROM work_items WHERE task=? AND run=? AND state!='accepted'",
                         scope(task)).fetchone()[0]
    if remaining < pending + len(questions) + 1 or task["max_total_tokens"] - task["tokens_used"] < 4000:
        raise ValueError("Reserve remaining budget for synthesis. Answer directly.")
    # Each child receives exactly the same pinned prerequisites as its parent.
    # Replacing the edges rather than appending to them keeps fan-in bounded.
    deps = [r[0] for r in db.execute("SELECT input FROM work_edges WHERE consumer=?", (row["id"],))]
    db.execute("DELETE FROM work_edges WHERE consumer=?", (row["id"],))
    for question in questions:
        child = add(db, task, "solve", question.strip(), depth=row["depth"] + 1)
        db.executemany("INSERT INTO work_edges VALUES(?,?)", [(child, n) for n in deps])
        db.execute("INSERT INTO work_edges VALUES(?,?)", (row["id"], child))
    db.execute("""UPDATE work_items SET kind='join',state='waiting',lease='',problem='',draft='',failures=0
                  WHERE id=?""", (row["id"],))


def counts(db, task):
    return dict(db.execute("SELECT state,count(*) FROM work_items WHERE task=? AND run=? GROUP BY state", scope(task)))


def inspect(db, task, after=0, query="", state="", limit=40, kind=""):
    db.row_factory = sqlite3.Row
    where = "w.task=? AND w.run=? AND w.id>?"
    args = [*scope(task), after]
    if kind:
        where += " AND w.kind=?"
        args.append(kind)
    elif task.get("contract") and not query.strip():
        where += " AND w.kind!='source'"
    if state:
        where += " AND w.state=?"
        args.append(state)
    if query.strip():
        where += " AND w.id IN (SELECT rowid FROM work_search WHERE work_search MATCH ?)"
        args.append('"' + query.strip().replace('"', '""') + '"')
    rows = db.execute(f"""SELECT w.id,w.kind,w.purpose,w.source,w.state,w.problem,w.failures,w.version,
                            substr(w.draft,1,400) AS draft, r.content,r.evidence,r.inputs,
                            (SELECT group_concat(input) FROM work_edges WHERE consumer=w.id) AS dependencies
                           FROM work_items w LEFT JOIN work_results r ON w.id=r.item AND w.version=r.version
                           WHERE {where} ORDER BY w.id LIMIT ?""", (*args, limit + 1)).fetchall()
    page = dict(counts=counts(db, task), items=[dict(r) for r in rows[:limit]], more=len(rows) > limit)
    if task.get("contract"):
        import workspace_reasoning as reasoning
        page["metrics"] = reasoning.metrics(db, task)
    return page


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def save_file(root, task, filename, content):
    name = f"PersistentTasks/{task['id']}/run-{task['run_number']}/{filename}"
    path = resolve_datauser_path(name, root_dir=root)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        from tempfile import NamedTemporaryFile
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            stream.write(content.encode("utf-8"))
        Path(stream.name).replace(path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest(content):
        raise ValueError("Workspace file changed outside the task")
    return name
