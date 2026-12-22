"""Only request metadata is durable. Never retain messages, tool inputs or provider replies."""
import logging
import sqlite3
import time
from contextlib import closing
from datetime import datetime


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
            # There is no reliable finish time for an interrupted request.
            db.execute("UPDATE calls SET status='interrupted', ended=COALESCE(started,queued) WHERE ended IS NULL")
            db.execute("DELETE FROM calls WHERE ended < ?", (time.time() - max(WINDOWS),))

    def enqueue(self, request):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            return db.execute("""INSERT INTO calls(source,job,kind,model,priority,queued,status)
                VALUES(:source,:job,:kind,:model,:priority,:queued,'waiting')""", request).lastrowid

    def update(self, key, status, result=None):
        result = result or {}
        try:
            with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                if status == "running":
                    db.execute("UPDATE calls SET started=?,status=? WHERE id=?", (time.time(), status, key))
                else:
                    db.execute("""UPDATE calls SET ended=?,status=?,input_tokens=?,output_tokens=? WHERE id=?""",
                               (time.time(), status, result.get("prompt_tokens"), result.get("completion_tokens"), key))
                    db.execute("DELETE FROM calls WHERE ended < ?", (time.time() - max(WINDOWS),))
        except sqlite3.Error:
            # A failed metrics write must not cause the caller to repeat successful work.
            self.warning = "Call history could not be updated. Measurements may be incomplete."
            logging.exception(self.warning)

    def snapshot(self, seconds):
        now = time.time()
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("""SELECT * FROM calls WHERE ended IS NULL OR ended>=?
                                 ORDER BY queued DESC,id DESC""", (min(midnight, now - seconds),))
            return summarise(rows, now, seconds, midnight, self.warning)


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
