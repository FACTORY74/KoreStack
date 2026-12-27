"""Activity summaries and separate, on-demand call diagnostics."""
import logging
import sqlite3
import time
from contextlib import closing
from datetime import datetime

from . import call_log


WINDOWS = {900: 15, 3600: 60, 21600: 300, 86400: 900, 604800: 3600}


class Activity:
    def __init__(self, path):
        self.path = path
        self.warning = ""
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS calls (
                id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, job TEXT, kind TEXT,
                model TEXT, priority INTEGER, queued REAL, started REAL, ended REAL,
                status TEXT, input_tokens INTEGER, output_tokens INTEGER
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS calls_end ON calls(ended)")
            db.execute("""CREATE TABLE IF NOT EXISTS capacity (
                bucket INTEGER, model TEXT, samples INTEGER, demand INTEGER,
                paused INTEGER, background INTEGER, PRIMARY KEY(bucket,model))""")
            db.execute("""CREATE TABLE IF NOT EXISTS call_logs (
                call_id INTEGER PRIMARY KEY REFERENCES calls(id) ON DELETE CASCADE,
                inputs BLOB NOT NULL, outputs BLOB
            )""")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("""CREATE TABLE IF NOT EXISTS research_runs (
                call_id INTEGER PRIMARY KEY REFERENCES calls(id) ON DELETE CASCADE,
                mode TEXT, success INTEGER, tools INTEGER, tokens INTEGER, seconds REAL,
                searches INTEGER, failed INTEGER, empty INTEGER, sources INTEGER,
                questions INTEGER, covered INTEGER
            )""")
            # There is no reliable finish time for an interrupted request.
            db.execute("UPDATE calls SET status='interrupted', ended=COALESCE(started,queued) WHERE ended IS NULL")
            db.execute("DELETE FROM calls WHERE ended < ?", (time.time() - max(WINDOWS),))

    def sample(self, now, model, demand, paused, background):
        """Record a point observation, never fill in missing intervals after a restart."""
        bucket = int(now // 900) * 900
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("""INSERT INTO capacity VALUES(?,?,1,?,?,?)
                       ON CONFLICT(bucket,model) DO UPDATE SET samples=samples+1,
                       demand=demand+excluded.demand,paused=paused+excluded.paused,
                       background=background+excluded.background""",
                       (bucket, model, int(demand), int(paused), int(background)))
            db.execute("DELETE FROM capacity WHERE bucket<?", (bucket - 56 * 86400,))
            # Compare actual local weekday and quarter-hour, including DST changes.
            rows = db.execute("""SELECT bucket,samples,demand FROM capacity
                                 WHERE model=? AND bucket<? AND samples-paused>=40
                                 AND strftime('%w %H:%M',bucket,'unixepoch','localtime') =
                                     strftime('%w %H:%M',?,'unixepoch','localtime')""", (model, bucket, bucket))
            history = [busy / samples for _, samples, busy in rows]
        return dict(bucket=bucket, observations=len(history),
                    demand_fraction=sum(history) / len(history) if history else None)

    def enqueue(self, request, settings):
        inputs = call_log.inputs(request, settings)
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            key = db.execute("""INSERT INTO calls(source,job,kind,model,priority,queued,status)
                VALUES(:source,:job,:kind,:model,:priority,:queued,'waiting')""", request).lastrowid

            db.execute("INSERT INTO call_logs(call_id,inputs) VALUES(?,?)", (key, inputs))
            return key

    def retarget(self, key, request, settings):
        inputs = call_log.inputs(request, settings)
        try:
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                db.execute("UPDATE calls SET model=? WHERE id=?", (request["model"], key))
                db.execute("UPDATE call_logs SET inputs=? WHERE call_id=?", (inputs, key))
        except sqlite3.Error:
            self.warning = "Call history could not record the new model."
            logging.exception(self.warning)

    def detail(self, key):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT c.*,l.inputs,l.outputs FROM calls c JOIN call_logs l ON l.call_id=c.id "
                             "WHERE c.id=?", (key,)).fetchone()
        if row is None:
            return None
        return {"id": key, "status": row["status"], "log": call_log.render(row)}

    def update(self, key, status, result=None, trace=None):
        result = result or {}
        trace = trace or {}
        try:
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                if status == "running":
                    db.execute("UPDATE calls SET started=?,status=? WHERE id=?", (time.time(), status, key))
                else:
                    ended = time.time()
                    db.execute("PRAGMA foreign_keys=ON")
                    outputs = call_log.encode({**trace, **({"result": result} if result else {})})
                    db.execute("UPDATE calls SET ended=?,status=?,input_tokens=?,output_tokens=? WHERE id=?",
                               (ended, status, *call_log.metrics(trace, result), key))
                    db.execute("UPDATE call_logs SET outputs=? WHERE call_id=?", (outputs, key))
                    db.execute("DELETE FROM calls WHERE ended < ?", (time.time() - max(WINDOWS),))
        except sqlite3.Error:
            # A failed metrics write must not cause the caller to repeat successful work.
            self.warning = "Call history could not be updated. Measurements may be incomplete."
            logging.exception(self.warning)

    def record_research(self, key, metrics):
        """Attach aggregate metrics to the final call, sharing its retention and deletion."""
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            return bool(db.execute("""INSERT OR REPLACE INTO research_runs
                SELECT id, :mode, :success, :tools, :tokens, :seconds, :searches, :failed, :empty,
                       :sources, :questions, :covered FROM calls WHERE id=:key AND ended IS NOT NULL""",
                dict(metrics, key=key)).rowcount)

    def snapshot(self, seconds):
        now = time.time()
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT * FROM calls WHERE ended IS NULL OR ended>=?
                                 ORDER BY queued DESC,id DESC""", (min(midnight, now - seconds),))
            result = summarise(rows, now, seconds, midnight, self.warning)
            result["research"] = [dict(row) for row in db.execute("""
                SELECT mode, count(*) AS runs, sum(success) AS completed,
                       avg(CASE WHEN success THEN tools END) AS tools,
                       avg(CASE WHEN success THEN tokens END) AS tokens,
                       avg(CASE WHEN success THEN seconds END) AS seconds,
                       avg(CASE WHEN success THEN sources END) AS sources,
                       sum(searches) AS searches, sum(failed) AS failed, sum(empty) AS empty,
                       sum(covered) AS covered, sum(questions) AS questions
                FROM research_runs JOIN calls ON calls.id=research_runs.call_id
                WHERE ended>=? GROUP BY mode ORDER BY mode""", (now - seconds,))]
            return result


def summarise(rows, now, seconds, midnight, warning=""):
    width = WINDOWS[seconds]
    # Keep the last bucket open until its clock boundary, not until the next poll.
    start = (int(now) // width + 1) * width - seconds
    load = [0.0] * (seconds // width)
    waiting = [0.0] * len(load)
    calls, queue, active = [], [], []
    sources = {}
    count = failed = tokens = 0
    today = dict(calls=0, tokens=0, utilisation=0.0)

    def add(series, left, right):
        # Integrate the intersection with each bucket rather than counting starts.
        left, right = max(start, left), min(now, right)
        if right <= left:
            return
        for i in range(int((left - start) // width), min(len(series), int((right - start) // width) + 1)):
            edge = start + i * width
            series[i] += (min(right, edge + width) - max(left, edge)) / width

    for row in rows:
        end = row["ended"] if row["ended"] is not None else now
        began = row["started"]
        usage = (row["input_tokens"] or 0) + (row["output_tokens"] or 0)
        if end >= midnight:
            today["tokens"] += usage
            today["calls"] += row["queued"] >= midnight
            if began is not None and now > midnight:
                today["utilisation"] += max(0, end - max(midnight, began)) / (now - midnight)
        if end <= start:
            continue
        count += 1
        failed += row["status"] in ("failed", "interrupted", "expired")
        tokens += usage
        source = sources.setdefault(row["source"], dict(source=row["source"], count=0, seconds=0, tokens=0))
        source["count"] += 1
        source["tokens"] += usage
        add(waiting, row["queued"], end if began is None else began)
        if began is not None:
            add(load, began, end)
            source["seconds"] += max(0, end - max(start, began))
        item = dict(row)
        if began is None:
            item["started"] = row["queued"]
        if row["ended"] is None:
            (queue if began is None else active).append(item)
        if len(calls) < 200:
            calls.append(item)
    return dict(now=now, start=start, width=width, load=load, waiting=waiting,
                demand=[a + b for a, b in zip(load, waiting)], calls=calls, queue=queue,
                active=active, count=count, failed=failed, tokens=tokens, today=today, warning=warning,
                sources=list(sources.values()))
