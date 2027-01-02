"""One active batch per lab database. Commit each case independently of model calls."""
import json
import sqlite3
from contextlib import closing


class Store:
    def __init__(self, path):
        self.path = path

    def connect(self):
        return sqlite3.connect(self.path, timeout=10, isolation_level=None)

    def initialise(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS batches(
                    id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP,
                    seed INTEGER, requested INTEGER, probe INTEGER, status TEXT, error TEXT,
                    catalogue TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS active_batch ON batches((1))
                    WHERE status IN ('running','stopping');
                CREATE TABLE IF NOT EXISTS cases(
                    batch INTEGER, position INTEGER, payload TEXT, PRIMARY KEY(batch,position));
                UPDATE cases SET payload=json_set(payload,'$.status','error','$.reason','Interrupted')
                    WHERE batch IN (SELECT id FROM batches WHERE status IN ('running','stopping'))
                    AND json_extract(payload,'$.status')='pending';
                UPDATE batches SET status='interrupted' WHERE status IN ('running','stopping');
            """)

            if "suite" not in {row[1] for row in db.execute("PRAGMA table_info(batches)")}:
                db.execute("ALTER TABLE batches ADD COLUMN suite TEXT NOT NULL DEFAULT 'news'")

    def start(self, seed, count, probe, suite="news"):
        with closing(self.connect()) as db:
            return db.execute("""INSERT INTO batches(seed,requested,probe,suite,status)
                                 VALUES(?,?,?,?,'running')""", (seed, count, probe, suite)).lastrowid

    def snapshot(self, batch, catalogue, web):
        data = dict(groups=catalogue.groups, questions=catalogue.questions,
                    threshold=catalogue.threshold, web=web)
        with closing(self.connect()) as db:
            db.execute("UPDATE batches SET catalogue=? WHERE id=?", (json.dumps(data), batch))

    def save(self, batch, position, case):
        with closing(self.connect()) as db:
            db.execute("INSERT OR REPLACE INTO cases VALUES(?,?,?)", (batch, position, json.dumps(case)))

    def stop(self, batch):
        with closing(self.connect()) as db:
            db.execute("UPDATE batches SET status='stopping' WHERE id=? AND status='running'", (batch,))

    def stopping(self, batch):
        with closing(self.connect()) as db:
            return db.execute("SELECT status FROM batches WHERE id=?", (batch,)).fetchone()[0] != "running"

    def finish(self, batch, status, error=None):
        with closing(self.connect()) as db:
            db.execute("UPDATE batches SET status=?,error=? WHERE id=?", (status, error, batch))

    def report(self, batch=None):
        with closing(self.connect()) as db:
            db.row_factory = sqlite3.Row
            history = [dict(row) for row in db.execute("""
                SELECT id,created,seed,requested,probe,suite,status,error FROM batches ORDER BY id DESC LIMIT 100""")]
            if not history:
                return dict(history=[], cases=[], tools=[])
            batch = batch or history[0]["id"]
            cases = [json.loads(row[0]) for row in db.execute(
                "SELECT payload FROM cases WHERE batch=? ORDER BY position", (batch,))]
            mode = db.execute("SELECT probe,suite FROM batches WHERE id=?", (batch,)).fetchone()
            if not mode:
                raise KeyError(batch)
            # Separate decision-only measurements from native proposal tests.
            # Aggregate names in SQLite. Never load historical prompts or catalogues into the dashboard.
            tools = [dict(row) for row in db.execute("""
                WITH graded AS (
                    SELECT json_extract(payload,'$.target') AS target,
                           json_extract(payload,'$.offered') AS offered,
                           json_extract(payload,'$.proposed') AS proposed,
                           COALESCE(json_extract(payload,'$.execution.ran'),0) AS ran,
                           COALESCE(json_extract(payload,'$.execution.verified'),0) AS verified
                    FROM cases JOIN batches ON id=batch
                    WHERE probe=? AND suite=? AND json_extract(payload,'$.status') IN ('pass','review')
                    AND (suite='execution' OR json_type(payload,'$.assessment')='text')
                ), hits AS (
                    SELECT target AS name, 1 AS tested,
                           target IN (SELECT value FROM json_each(offered)) AS offered_hit,
                           target IN (SELECT value FROM json_each(proposed)) AS requested_hit,
                           ran, verified, 0 AS unexpected
                    FROM graded
                    UNION ALL
                    SELECT value, 0, 0, 0, 0, 0, 1 FROM graded, json_each(proposed) WHERE value != target
                )
                SELECT name, SUM(tested) AS tested, SUM(offered_hit) AS offered,
                       SUM(requested_hit) AS requested, SUM(ran) AS ran, SUM(verified) AS verified, SUM(unexpected) AS unexpected
                FROM hits GROUP BY name ORDER BY name
            """, tuple(mode))]
        metric = "verified" if mode[1] == "execution" else "requested" if mode[0] else "offered"
        tools.sort(key=lambda t: t["tested"] - t[metric] + t["unexpected"],
                   reverse=True)
        return dict(history=history, cases=cases, tools=tools)
