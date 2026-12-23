"""Durable task checkpoints. Only the next due step enters the shared execution queue."""
import json
import logging
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator
from typing import Literal

from KoreCommon.datauser_fs import resolve_datauser_path
from task_operations import attach_operations, delete_operations, init_operations, operation_scope, read_operations
from task_sources import network_summary, observe
import task_workspace as workspace
import workspace_worker

MAX_AUTOMATIC_RECOVERY_ATTEMPTS = 3
MAX_EXPLORATION_BRANCHES = 3
INITIAL_STATE_FIELDS = (
    "objective",
    "criteria",
    "kind",
    "interval",
    "max_cycles",
    "minutes",
    "max_total_tokens",
    "mode", "deliverable", "notify", "deadline", "watch_path", "watch_feed", "network_id", "source_path", "reasoning",
)


def task_initial_state(task):
    saved = task.get("initial_state")
    if isinstance(saved, dict) and saved:
        return dict(saved)
    return {field: task[field] for field in INITIAL_STATE_FIELDS if field in task}


class TaskRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    objective: str = Field(min_length=1, max_length=5000)
    criteria:  str = Field(min_length=1, max_length=2000)
    kind: Literal["agent", "demo"] = "agent"
    mode: Literal["auto", "direct", "batch", "research", "investigate", "monitor", "optimise", "workspace"] = "auto"
    source_path: str = Field(default="", max_length=1000)
    reasoning: Literal["auto", "standard", "proposal", "investigation"] = "auto"
    deliverable: str = Field(default="", max_length=1000)
    notify: bool = False
    deadline: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    watch_path: str = Field(default="", max_length=1000)
    watch_feed: bool = False
    network_id: str = Field(default="", pattern=r"^[A-Za-z0-9_-]{0,128}$")
    interval:   int = Field(default=5, ge=1, le=86400)
    max_cycles: int = Field(default=500, ge=1, le=100_000)
    minutes:    int = Field(default=1440, ge=1, le=10080)
    max_total_tokens: int = Field(default=2_000_000, ge=10_000, le=100_000_000)

    @model_validator(mode="after")
    def check_monitor(self):
        if self.reasoning != "auto" and self.mode != "workspace":
            raise ValueError("Choose workspace mode to select a reasoning strategy.")
        if self.reasoning in ("proposal", "investigation") and self.deliverable.lower() not in (
                "", "markdown report", "comparison report"):
            raise ValueError("Structured investigations produce Markdown. Choose Markdown report or Automatic.")
        if self.mode == "workspace" and self.kind != "agent":
            raise ValueError("Workspaces require an agent task.")
        if self.mode != "workspace" and (self.source_path or self.max_cycles > 500):
            raise ValueError("Source paths and more than 500 initial cycles require workspace mode.")
        if self.watch_path and self.watch_feed:
            raise ValueError("Choose either a file or KoreFeed to monitor.")
        if (self.watch_path or self.watch_feed) and (self.mode != "monitor" or self.kind != "agent"):
            raise ValueError("A change source requires monitor mode.")
        return self


class PlanItem(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    status: Literal["pending", "in_progress", "completed", "blocked", "skipped"] = "pending"
    success_measure: str = Field(min_length=1, max_length=500)
    evidence: str = Field(default="", max_length=1000)
    depends_on: list[str] = Field(default_factory=list, max_length=30)
    required_tools: list[str] = Field(default_factory=list, max_length=20)
    work_product: str = Field(default="", max_length=1000)


class TaskOrganization(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    strategy: Literal["direct", "batch", "research", "monitor", "investigate"] = "research"
    task_summary: str = Field(min_length=1, max_length=1000)
    deliverable: str = Field(min_length=1, max_length=1000)
    acceptance_checks: list[str] = Field(min_length=1, max_length=20)
    relevant_tools: list[str] = Field(default_factory=list, max_length=50)
    tool_strategy: str = Field(min_length=1, max_length=2000)
    working_data_strategy: str = Field(min_length=1, max_length=2000)


class EvidenceReference(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    kind: Literal["url", "file", "tool_result", "record", "other"]
    reference: str = Field(min_length=1, max_length=1000)
    supports: str = Field(min_length=1, max_length=500)


class ExplorationApproach(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    approach: str = Field(min_length=1, max_length=500)
    hypothesis: str = Field(min_length=1, max_length=1000)
    test_method: str = Field(min_length=1, max_length=1000)
    success_measure: str = Field(min_length=1, max_length=500)
    required_tools: list[str] = Field(default_factory=list, max_length=20)


class ExplorationResult(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    branch_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    verdict: Literal["supported", "rejected", "inconclusive"]
    action: str = Field(min_length=1, max_length=1000)
    outcome: str = Field(min_length=1, max_length=1500)
    criteria_fit: str = Field(min_length=1, max_length=1000)
    evidence_refs: list[EvidenceReference] = Field(min_length=1, max_length=10)


class ExplorationDecision(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    selected_branch_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    comparison: str = Field(min_length=1, max_length=2000)
    selection_rationale: str = Field(min_length=1, max_length=1000)


class TaskAttempt(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    approach: str = Field(min_length=1, max_length=300)
    alternatives_considered: list[str] = Field(min_length=2, max_length=5)
    selection_rationale: str = Field(min_length=1, max_length=1000)
    action: str = Field(min_length=1, max_length=1000)
    outcome: str = Field(min_length=1, max_length=1500)
    lesson: str = Field(min_length=1, max_length=1000)
    evidence_refs: list[EvidenceReference] = Field(default_factory=list, max_length=10)

    @field_validator("alternatives_considered")
    @classmethod
    def validate_alternatives(cls, value):
        normalized = [alternative.casefold() for alternative in value]
        if any(not alternative for alternative in value):
            raise ValueError("Alternatives must not be empty")
        if len(normalized) != len(set(normalized)):
            raise ValueError("Alternatives must be distinct")
        return value


class Step(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    status: Literal["continue", "completed", "blocked"]
    summary: str = Field(min_length=1, max_length=8000)
    next_action: str | None = Field(default="", max_length=2000)
    organization: TaskOrganization | None = None
    batch_items: list[str] = Field(default_factory=list, max_length=10000)
    batch_results: dict[str, str] = Field(default_factory=dict, max_length=10)
    exploration_plan: list[ExplorationApproach] | None = Field(default=None, min_length=2, max_length=MAX_EXPLORATION_BRANCHES)
    exploration_result: ExplorationResult | None = None
    exploration_decision: ExplorationDecision | None = None
    criteria_met: bool | None = None
    completion_evidence: str = Field(default="", max_length=4000)
    unmet_criteria: list[str] = Field(default_factory=list)
    plan: list[PlanItem] = Field(default_factory=list, max_length=30)
    attempt: TaskAttempt | None = None
    quality_review: str = Field(default="", max_length=2000)
    retryable: bool = False
    reviewer_verdict: Literal["accepted", "rejected"] | None = None
    reviewer_findings: list[str] = Field(default_factory=list, max_length=20)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)


def next_exploration_branch(task):
    if task.get("exploration_decision"):
        return None
    completed = {
        str(result.get("branch_id") or "")
        for result in task.get("exploration_results", [])
        if isinstance(result, dict)
    }
    return next(
        (
            branch
            for branch in task.get("exploration_plan", [])
            if str(branch.get("id") or "") not in completed
        ),
        None,
    )


def task_session_id(task):
    session = "task_" + str(task["id"])
    run_number = task.get("run_number", 1)
    if run_number > 1:
        session += f"_run_{run_number}"
    branch = next_exploration_branch(task) if task.get("organization") else None
    if branch:
        session += f"_branch_{branch['id']}"
    return session


class Unavailable(Exception):
    """A dependency was unavailable before any agent action started."""


def demonstrate(task, folder):
    folder.mkdir(parents=True, exist_ok=True)
    number = task["cycles"]
    names  = [f"{i:02}.txt" for i in range(1, number + 1)]
    rows   = []
    for name in names:
        path = folder / name
        prefix = f"{task['id']} {name} "
        if name == names[-1] and not path.exists():
            with path.open("x", encoding="utf-8") as out:
                out.write(prefix + datetime.now(timezone.utc).isoformat() + "\n")
                out.write("Previous files: " + (", ".join(names[:-1]) or "none") + "\n")
        content = path.read_text(encoding="utf-8")
        if not content.startswith(prefix) or not content.endswith(
            "Previous files: " + (", ".join(names[:len(rows)]) or "none") + "\n"
        ):
            raise ValueError(f"Check unexpected contents of {path}")
        rows.append(content.splitlines()[0])
    if number == 10:
        report = folder / "summary.txt"
        body   = "\n".join(rows) + "\n"
        if not report.exists():
            with report.open("x", encoding="utf-8") as out:
                out.write(body)
        if report.read_text(encoding="utf-8") != body:
            raise ValueError("Unexpected summary contents")
        return Step(status="completed", summary="Verified all ten files and summary.txt",
                    criteria_met=True, completion_evidence="Verified all ten files and summary.txt")
    return Step(status="continue", summary=f"Verified {names[-1]}", next_action=f"Create {number+1:02}.txt")


def evaluate_step(task, runner, clock):
    """Run one step outside the transaction and apply checkpoint and retry rules."""
    try:
        step = demonstrate(task, Path(task["folder"])) if task["kind"] == "demo" else runner(task)
        task["prompt_tokens_used"] = task.get("prompt_tokens_used", 0) + step.prompt_tokens
        task["completion_tokens_used"] = task.get("completion_tokens_used", 0) + step.completion_tokens
        task["tokens_used"] = task["prompt_tokens_used"] + task["completion_tokens_used"]
        if step.retryable and step.status != "continue":
            raise ValueError("Retryable checkpoints must use status=continue")
        if step.status == "continue" and not step.next_action:
            raise ValueError("Missing next action. Review the reported result. " + step.summary)
        previous_attempt = {
            name: value for name, value in (task.get("attempts") or [{}])[-1].items()
            if name not in ("cycle", "at")
        }
        structured_progress = (
            bool(step.batch_items or step.batch_results) or
            (bool(step.plan) and [item.model_dump() for item in step.plan] != task.get("plan", []))
            or (step.attempt is not None and step.attempt.model_dump() != previous_attempt)
            or (step.exploration_plan is not None and [
                item.model_dump() for item in step.exploration_plan
            ] != task.get("exploration_plan", []))
            or step.exploration_result is not None
            or step.exploration_decision is not None
            or step.completion_evidence != task.get("completion_evidence", "")
            or step.unmet_criteria != task.get("unmet_criteria", [])
        )
        if (not task.get("mode") and step.status == "continue" and step.summary == task["summary"]
                and step.next_action == task["next_action"] and not structured_progress):
            raise ValueError("Repeated checkpoint without progress")
        if step.batch_items:
            task["batch_items"] = step.batch_items
        if step.batch_results:
            task.setdefault("batch_results", {}).update(step.batch_results)
        if step.plan:
            updated_plan = [item.model_dump() for item in step.plan]
            if updated_plan != task.get("plan", []):
                revisions = task.get("plan_history", [])
                revisions.append({
                    "cycle": task["cycles"],
                    "at": clock(),
                    "steps": updated_plan,
                })
                task["plan_history"] = revisions[-50:]
            task["plan"] = updated_plan
        if step.organization is not None:
            task["organization"] = step.organization.model_dump()
        if step.exploration_plan is not None:
            task["exploration_plan"] = [item.model_dump() for item in step.exploration_plan]
        if step.exploration_result is not None:
            results = task.get("exploration_results", [])
            result = step.exploration_result.model_dump()
            results = [item for item in results if item.get("branch_id") != result["branch_id"]]
            results.append(result)
            task["exploration_results"] = results
        if step.exploration_decision is not None:
            task["exploration_decision"] = step.exploration_decision.model_dump()
        if step.attempt:
            attempts = task.get("attempts", [])
            attempt = step.attempt.model_dump()
            attempt.update(cycle=task["cycles"], at=clock())
            attempts.append(attempt)
            task["attempts"] = attempts[-100:]
        if step.quality_review:
            task["quality_review"] = step.quality_review
        if step.reviewer_verdict:
            task["reviewer_verdict"] = step.reviewer_verdict
            task["reviewer_findings"] = step.reviewer_findings
            reviews = task.get("review_history", [])
            reviews.append({
                "cycle": task["cycles"],
                "at": clock(),
                "verdict": step.reviewer_verdict,
                "findings": step.reviewer_findings,
            })
            task["review_history"] = reviews[-50:]
        task.update(summary=step.summary, next_action=step.next_action or "",
                    retries=task["retries"] + 1 if step.retryable else 0,
                    criteria_met=step.criteria_met, completion_evidence=step.completion_evidence,
                    unmet_criteria=step.unmet_criteria)
        if not step.retryable:
            task["last_valid_summary"] = step.summary
        if step.retryable:
            if task["retries"] <= MAX_AUTOMATIC_RECOVERY_ATTEMPTS:
                status, delay, event = "sleeping", task["interval"], "Retry"
                message = (
                    f"Automatic recovery {task['retries']}/{MAX_AUTOMATIC_RECOVERY_ATTEMPTS} "
                    "scheduled after the agent failed to return a usable checkpoint."
                )
            else:
                status, delay, event = "blocked", 0, "Review required"
                message = (
                    f"Automatic recovery exhausted after {MAX_AUTOMATIC_RECOVERY_ATTEMPTS} attempts. "
                    "Review the latest log and any file changes before resuming."
                )
        else:
            unfinished_plan = [
                item for item in task.get("plan", [])
                if item.get("status") not in ("completed", "skipped")
            ]
            completion_verified = (
                step.criteria_met is True
                and bool(step.completion_evidence.strip())
                and not step.unmet_criteria
                and not unfinished_plan
                and not set(task.get("batch_items", [])).difference(task.get("batch_results", {}))
                and (task["kind"] != "agent" or step.reviewer_verdict == "accepted")
            )
            if step.status == "completed" and not completion_verified:
                issues = []
                if step.criteria_met is not True:
                    issues.append("all success criteria were not explicitly verified")
                if not step.completion_evidence.strip():
                    issues.append("completion evidence was missing")
                if step.unmet_criteria:
                    issues.append("unmet criteria: " + "; ".join(step.unmet_criteria))
                if unfinished_plan:
                    issues.append("persistent plan has unfinished steps")
                if set(task.get("batch_items", [])).difference(task.get("batch_results", {})):
                    issues.append("batch has unfinished items")
                if task["kind"] == "agent" and step.reviewer_verdict != "accepted":
                    issues.append("separate completion review was not accepted")
                reason = "Completion rejected: " + "; ".join(issues) + "."
                if step.next_action or step.unmet_criteria or unfinished_plan:
                    task["criteria_met"] = False
                    if unfinished_plan:
                        remaining = "; ".join(
                            str(item.get("title") or item.get("id") or "untitled")
                            for item in unfinished_plan[:5]
                        )
                        task["unmet_criteria"] = list(dict.fromkeys(
                            task["unmet_criteria"] + ["Complete remaining plan steps: " + remaining]
                        ))
                    if not task["next_action"]:
                        task["next_action"] = (
                            "Complete plan step: "
                            + str(unfinished_plan[0].get("title") or unfinished_plan[0].get("id"))
                            if unfinished_plan
                            else "Address the unmet success criteria and verify the result."
                        )
                    status, delay, event = "sleeping", task["interval"], "Checkpoint"
                    message = reason + " Continuing with: " + task["next_action"]
                else:
                    status, delay, event = "blocked", 0, "Review required"
                    message = reason + " Review the checkpoint and resume with a specific next action."
            else:
                status  = "sleeping" if step.status == "continue" else step.status
                delay   = task["interval"]
                event   = "Review required" if step.status == "blocked" else "Checkpoint"
                message = step.summary
            if (status == "sleeping" and task.get("max_total_tokens") is not None
                    and task["tokens_used"] >= task["max_total_tokens"]):
                status, delay, event = "failed", 0, "Limit"
                message += " Total model-token budget reached."
    except Unavailable as exc:
        task["retries"] += 1
        status  = "sleeping" if task["retries"] <= 3 else "failed"
        delay   = 30 * 2 ** (task["retries"] - 1)
        event   = "Retry" if status == "sleeping" else "Failed"
        message = str(exc)
    except Exception as exc:
        status, delay, event, message = "blocked", 0, "Review required", str(exc) or type(exc).__name__
        if task["kind"] == "demo":
            task["cycles"] -= 1
    return status, delay, event, message


class TaskStore:
    def __init__(self, root: Path, output: Path, clock=time.time):
        self.path   = root / "persistent_tasks.sqlite3"
        self.data_root = output
        self.output = output / "PersistenceTest"
        self.clock  = clock
        self._execution_lock = threading.Lock()
        self._executing: set[str] = set()

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def start(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect(True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, status TEXT, due REAL, body TEXT)")
            db.execute("CREATE INDEX IF NOT EXISTS schedule ON tasks(status,due)")
            db.execute("CREATE TABLE IF NOT EXISTS events(task TEXT, at REAL, event TEXT, message TEXT)")
            db.execute("CREATE INDEX IF NOT EXISTS history ON events(task)")
            init_operations(db)
            workspace.init(db)
            for body, in db.execute("SELECT body FROM tasks WHERE status IN ('pending','sleeping','running','pausing')").fetchall():
                task = json.loads(body)
                task["recoveries"] += 1
                reason = "Restored saved checkpoint"
                if task["status"] in ("running", "pausing"):
                    if task.get("mode") == "workspace":
                        workspace_worker.recover(db, task)
                        task["status"] = "paused" if task["status"] == "pausing" else "pending"
                    elif task["kind"] == "demo":
                        task["status"] = "paused" if task["status"] == "pausing" else "pending"
                        task["cycles"] -= 1
                    elif task.get("mode") and not any(
                        op["status"] in ("pending", "uncertain") for op in read_operations(db, task)
                    ):
                        task["status"] = "paused" if task["status"] == "pausing" else "pending"
                        reason = "Restored recorded operations; check unfinished work before continuing."
                    else:
                        task["status"] = "blocked"
                        task["timeout_review_required"] = True
                        reason = "Interrupted during execution. Check effects before resuming."
                    task.pop("active_since", None)
                self.save(db, task, "Recovered", reason)

    def save(self, db, task, event, message):
        now = self.clock()
        task.update(updated=now, activity=message)
        db.execute("INSERT OR REPLACE INTO tasks VALUES(?,?,?,?)",
                   (task["id"], task["status"], task["due"], json.dumps(task)))
        db.execute("INSERT INTO events VALUES(?,?,?,?)", (task["id"], now, event, message))

    def create(self, request, *, snapshot=None):
        now  = self.clock()
        if request.deadline is not None and request.deadline <= now:
            raise ValueError("Choose a future deadline.")
        if request.watch_path:
            resolve_datauser_path(request.watch_path, root_dir=self.data_root)
        key  = uuid.uuid4().hex
        task = dict(request.model_dump(), id=key, created=now, run_started=now, run_number=1,
                    due=now, status="pending", cycles=0, retries=0, recoveries=0,
                    summary="", next_action="Start the first verifiable action", note="", criteria_met=None,
                    active_seconds=0, stalls=0, outputs=[], observation="",
                    last_valid_summary="",
                    completion_evidence="", unmet_criteria=[], organization=None, exploration_plan=[],
                    exploration_results=[], exploration_decision=None, plan=[], plan_history=[],
                    attempts=[], quality_review="", reviewer_verdict=None, reviewer_findings=[],
                    review_history=[], prompt_tokens_used=0, completion_tokens_used=0,
                    tokens_used=0, timeout_review_required=False, run_history=[])
        if request.kind == "demo":
            task.update(objective="Ten-file persistence test", criteria="Verify 01.txt through 10.txt and summary.txt",
                        interval=30, max_cycles=10, folder=str(self.output / key), next_action="Create 01.txt")
        if request.network_id:
            task["network_result"] = network_summary(request.network_id)
        if request.mode != "workspace":
            task.pop("source_path", None)
            task.pop("reasoning", None)
        task["initial_state"] = task_initial_state(task)
        records = list(workspace.sources(self.data_root, request.source_path)) if snapshot is None else snapshot
        with self.connect(True) as db:
            if request.mode == "workspace":
                workspace.seed(db, task, records)
            self.save(db, task, "Created", "Waiting for the execution queue")
        return task

    def listing(self, summary=False):
        with self.connect() as db:
            if summary:
                db.row_factory = sqlite3.Row
                return [dict(row) for row in db.execute("""
                    SELECT id, status, json_extract(body, '$.kind') AS kind,
                           substr(json_extract(body, '$.objective'), 1, 180) AS objective,
                           json_extract(body, '$.cycles') AS cycles,
                           json_extract(body, '$.max_cycles') AS max_cycles,
                           json_extract(body, '$.updated') AS updated,
                           json_extract(body, '$.run_number') AS run_number,
                           json_extract(body, '$.notify') AS notify,
                           json_extract(body, '$.mode') AS mode,
                           json_extract(body, '$.activity') AS activity
                    FROM tasks ORDER BY rowid DESC
                """)]
            return [json.loads(row[0]) for row in db.execute("SELECT body FROM tasks ORDER BY rowid DESC")]

    @staticmethod
    def load(db, key):
        row = db.execute("SELECT body FROM tasks WHERE id=?", (key,)).fetchone()
        if not row:
            raise KeyError(key)
        return json.loads(row[0])

    def detail(self, key, after=0):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            task = self.load(db, key)
            watching = task["status"] == "sleeping" and (task.get("watch_feed") or task.get("watch_path"))
            if after and not watching and not db.execute("SELECT 1 FROM events WHERE task=? AND rowid>?", (key, after)).fetchone():
                return None
            limit = 200 if task.get("mode") == "workspace" else -1
            task["events"] = [dict(r) for r in db.execute(
                "SELECT rowid AS seq,at,event,message FROM events WHERE task=? AND rowid>? ORDER BY rowid DESC LIMIT ?",
                (key, after, limit))]
            if task.get("mode") == "workspace":
                task["workspace"] = workspace.inspect(db, task)
                task["operations"] = []
            else:
                attach_operations(db, task)
            if task.get("active_since") is not None:
                task["active_seconds"] += max(0, self.clock() - task["active_since"])
            return task

    def preview(self, key, path):
        expected = None
        with self.connect() as db:
            task = self.load(db, key)
            if task.get("mode") == "workspace":
                record = db.execute("SELECT digest FROM work_editions WHERE task=? AND run=? AND path=?",
                                    (*workspace.scope(task), path)).fetchone()
                if not record:
                    raise KeyError(path)
                expected = record[0]
            else:
                attach_operations(db, task)
        if path not in task["outputs"]:
            raise KeyError(path)
        file = resolve_datauser_path(path, root_dir=self.data_root)
        if not file.is_file():
            raise KeyError(path)
        with file.open("rb") as stream:
            content = stream.read(1_048_577)
        if len(content) > 1_048_576 or b"\x00" in content:
            raise ValueError("Preview requires a text file no larger than 1 MiB.")
        if expected and workspace.digest(content.decode("utf-8")) != expected:
            raise ValueError("Edition changed outside the workspace.")
        return content.decode("utf-8-sig")

    def retry_item(self, key, item):
        with self.connect(True) as db:
            task = self.load(db, key)
            if task.get("mode") != "workspace" or task["status"] not in ("paused", "blocked", "completed"):
                raise ValueError("Pause the workspace before retrying a branch.")
            if task.get("contract") and db.execute(
                    "SELECT 1 FROM work_items WHERE id=? AND state='accepted' AND kind IN ('outline','source')",
                    (item,)).fetchone():
                raise ValueError("Use source refresh for inputs or a new run for a different plan.")
            workspace.invalidate(db, task, item)
            if task.get("contract"):
                task["revision_counts"] = {}
            task.update(status="paused", completion_evidence="")
            self.save(db, task, "Branch reopened", task["next_action"])
            return task

    def refresh_sources(self, key):
        with self.connect() as db:
            snapshot = self.load(db, key)
        if not snapshot.get("source_path") or snapshot["status"] not in ("paused", "blocked", "completed"):
            raise ValueError("Pause a workspace with local input before checking for changes.")
        records = dict(workspace.sources(self.data_root, snapshot["source_path"]))
        with self.connect(True) as db:
            task = self.load(db, key)
            if task != snapshot:
                raise ValueError("Task changed during source scan. Try again.")
            count = workspace.refresh(db, task, records)
            if count:
                task.update(status="paused", completion_evidence="", revision_counts={})
            self.save(db, task, "Sources checked", f"{count} changed records")
            return task

    def delete(self, key, queue=None):
        with self._execution_lock:
            if key in self._executing:
                raise ValueError("This task is still executing; wait for its work session to stop before deleting it.")
            if queue is not None:
                queue_state = queue.get_state()
                queued_names = {
                    item.get("name")
                    for item in queue_state.get("pending", [])
                }
                active = queue_state.get("active") or {}
                if active.get("name"):
                    queued_names.add(active["name"])
                if "persistent_" + key in queued_names:
                    raise ValueError("This task is queued or running; wait for it to leave the execution queue before deleting it.")
            with self.connect(True) as db:
                task = self.load(db, key)
                if task["status"] in ("running", "pausing"):
                    raise ValueError("Pause or stop this task before deleting it.")
                db.execute("DELETE FROM events WHERE task=?", (key,))
                delete_operations(db, key)
                workspace.delete(db, key)
                db.execute("DELETE FROM tasks WHERE id=?", (key,))

    def control(self, key, action, note="", objective=None, criteria=None, *, extension=None):
        with self.connect(True) as db:
            task   = self.load(db, key)
            status = task["status"]
            if action == "extend" and status in ("paused", "blocked", "failed", "sleeping", "pending"):
                if task.get("deadline") is not None and self.clock() >= task["deadline"]:
                    raise ValueError("The absolute deadline has passed. Create a new task with a future deadline.")
                if not extension or not any(extension.values()):
                    raise ValueError("Specify an additional budget.")
                if status == "failed" and not task.get("limit_reached"):
                    raise ValueError("Only a budget failure can be extended.")
                for name, amount in extension.items():
                    if name not in ("minutes", "max_cycles", "max_total_tokens") or amount < 0:
                        raise ValueError("Invalid budget extension.")
                    if amount:
                        task[name] = task.get(name, 0) + amount
                if status == "failed":
                    task["status"] = "paused"
                task.pop("limit_reached", None)
                event, message = "Extended", "Additional budget: " + json.dumps(extension)
            elif action == "steer" and task["kind"] == "agent" and status in (
                "pending", "sleeping", "running", "pausing", "paused", "blocked"
            ):
                if not note.strip():
                    raise ValueError("Enter instructions to steer the task.")
                task["note"] = note.strip()
                task["steering_revision"] = task.get("steering_revision", 0) + 1
                if task.get("mode") == "workspace":
                    db.execute("UPDATE work_items SET draft='' WHERE id=?", (task["root_item"],))
                task["stalls"] = 0
                task["force_check"] = True
                if status == "sleeping":
                    task.update(status="pending", due=self.clock())
                event, message = "Instructions updated", note
            elif action == "reopen" and status in ("completed", "cancelled", "failed", "blocked"):
                now = self.clock()
                run_number = task.get("run_number", 1) + 1
                run_history = task.get("run_history", [])
                run_setup = {
                    field: task[field]
                    for field in INITIAL_STATE_FIELDS
                    if field in task
                }
                run_history.append({
                    "run_number": task.get("run_number", 1),
                    "status": status,
                    "run_setup": run_setup,
                    "initial_state": task_initial_state(task),
                    "summary": task.get("summary", ""),
                    "plan": task.get("plan", []),
                    "plan_history": task.get("plan_history", []),
                    "organization": task.get("organization"),
                    "batch_items": task.get("batch_items", []),
                    "batch_results": task.get("batch_results", {}),
                    "exploration_plan": task.get("exploration_plan", []),
                    "exploration_results": task.get("exploration_results", []),
                    "exploration_decision": task.get("exploration_decision"),
                    "attempts": task.get("attempts", []),
                    "quality_review": task.get("quality_review", ""),
                    "review_history": task.get("review_history", []),
                    "tokens_used": task.get("tokens_used", 0),
                    "active_seconds": task.get("active_seconds", 0),
                    "outputs": task.get("outputs", []),
                    "max_total_tokens": task.get("max_total_tokens"),
                })
                initial_state = task_initial_state(task)
                if objective is not None:
                    initial_state["objective"] = objective.strip()
                if criteria is not None:
                    initial_state["criteria"] = criteria.strip()
                if not initial_state.get("objective") or not initial_state.get("criteria"):
                    raise ValueError("A retry requires a non-empty objective and success criteria.")
                task.update(initial_state)
                task.setdefault("mode", "auto")
                task["initial_state"] = initial_state
                for field in ("baseline", "limit_reached", "active_since", "force_check",
                              "steering_revision", "first_output_at", "monitor_retries"):
                    task.pop(field, None)
                task.update(status="pending", due=now, run_started=now,
                            active_seconds=0, stalls=0, outputs=[], observation="",
                            run_number=run_number, cycles=0, retries=0, summary="",
                            next_action="Start the first verifiable action",
                            note=note, criteria_met=None,
                            last_valid_summary="",
                            completion_evidence="", unmet_criteria=[], organization=None,
                            batch_items=[], batch_results={},
                            exploration_plan=[], exploration_results=[], exploration_decision=None,
                            plan=[], plan_history=[],
                            attempts=[], quality_review="", reviewer_verdict=None,
                            reviewer_findings=[], review_history=[], prompt_tokens_used=0,
                            completion_tokens_used=0, tokens_used=0, timeout_review_required=False,
                            run_history=run_history[-20:])
                if task["kind"] == "demo":
                    task["folder"] = str(self.output / key / f"run-{run_number:02}")
                event = "Re-tried from start"
                if task["mode"] == "workspace":
                    task.pop("current_item", None)
                    workspace.seed(db, task, workspace.sources(self.data_root, task["source_path"]))
                message = f"Started run {run_number} from the saved setup"
            elif status in ("completed", "cancelled", "failed"):
                raise ValueError("This task has ended")
            elif action == "cancel":
                self._stop_timer(task)
                task["status"] = "cancelled"
                event = action.capitalize()
                message = note or "Requested by user"
            elif action == "pause" and status in ("pending", "running", "sleeping"):
                task["status"] = "pausing" if status == "running" else "paused"
                event = action.capitalize()
                message = note or "Requested by user"
            elif (action == "resume" and status in ("paused", "blocked")) or (
                action == "run" and status == "sleeping"
            ):
                if action == "resume" and task.get("timeout_review_required") and not note.strip():
                    raise ValueError(
                        "A work session timed out or was interrupted. Review its log and side effects, "
                        "then describe that review in Instructions before resuming."
                    )
                task.update(status="pending", due=self.clock(), retries=0, stalls=0,
                            monitor_retries=0, force_check=True)
                if task.get("mode") == "workspace" and status == "blocked":
                    task["revision_counts"] = {}
                    db.execute("""UPDATE work_items SET state='ready',failures=0
                                  WHERE task=? AND run=? AND state='blocked'""", workspace.scope(task))
                if note:
                    task["note"] = note
                task["timeout_review_required"] = False
                event = action.capitalize()
                message = note or "Requested by user"
            else:
                raise ValueError("Action unavailable in current state")
            self.save(db, task, event, message)
            return task

    def dispatch(self, queue, runner, shutdown):
        if queue.get_state()["queue_count"]:
            return
        with self.connect() as db:
            row = db.execute("SELECT body FROM tasks WHERE status IN ('pending','sleeping') AND due<=? "
                             "AND coalesce(json_extract(body,'$.mode'),'')!='workspace' "
                             "ORDER BY due,rowid LIMIT 1", (self.clock(),)).fetchone()
        if row:
            task = json.loads(row[0])
            key = task["id"]
            session = task_session_id(task)

            def cancel(reason):
                self.mark_interrupted(key, reason)
                from agent.orchestration.engine import request_stop_for_session
                request_stop_for_session(session, reason)

            queue.enqueue("persistent_" + key, "persistent",
                          lambda: None if shutdown.is_set() else self.execute(key, runner),
                          metadata={"session_id": session}, timeout_seconds=900, cancel_fn=cancel)

    def mark_interrupted(self, key, reason):
        with self.connect(True) as db:
            task = self.load(db, key)
            if task["status"] not in ("running", "pausing"):
                return
            self._stop_timer(task)
            task.update(
                status="blocked",
                timeout_review_required=True,
                next_action="Review the work-session log and any side effects before resuming.",
            )
            message = (
                f"Work session {reason}; cancellation was requested. The agent may continue in the "
                "background if it does not honor cancellation. Review its log and side effects before resuming."
            )
            self.save(db, task, "Review required", message)

    def monitor(self, queue, runner, shutdown):
        while not shutdown.wait(1):
            try:
                self.dispatch(queue, runner, shutdown)
            except Exception:
                logging.exception("Persistent task dispatch failed")

    def execute(self, key, runner):
        with self._execution_lock:
            if key in self._executing:
                return
            self._executing.add(key)
        try:
            with self.connect() as db:
                try:
                    task = self.load(db, key)
                except KeyError:
                    return
            if task.get("mode") == "workspace":
                return workspace_worker.execute(self, key, runner or workspace_worker.infer)
            return self._execute(key, runner)
        finally:
            with self._execution_lock:
                self._executing.discard(key)

    def _stop_timer(self, task):
        start = task.pop("active_since", None)
        if start is not None:
            task["active_seconds"] = task.get("active_seconds", 0) + max(0, self.clock() - start)

    def _limit(self, task):
        if task.get("deadline") is not None and self.clock() >= task["deadline"]:
            return "Absolute deadline reached"
        if task.get("max_total_tokens") is not None and task.get("tokens_used", 0) >= task["max_total_tokens"]:
            return "Total model-token budget reached"
        if task["cycles"] >= task["max_cycles"]:
            return "Cycle limit reached"
        if task.get("mode"):
            if task.get("active_seconds", 0) >= task["minutes"] * 60:
                return "Active processing time limit reached"
        elif self.clock() >= task.get("run_started", task["created"]) + task["minutes"] * 60:
            return "Elapsed time limit reached"
        return ""

    def _schedule(self, task, delay):
        due = self.clock() + delay
        if task.get("deadline") is not None:
            due = min(due, task["deadline"])
        if not task.get("mode"):
            due = min(due, task.get("run_started", task["created"]) + task["minutes"] * 60)
        task["due"] = due

    @staticmethod
    def _progress(task):
        completed = {
            (op["tool"], op.get("fingerprint") or op.get("reference"))
            for op in task["operations"] if op["status"] == "completed"
        }
        return completed, set(task.get("batch_results", {})), bool(task.get("batch_items"))

    def _execute(self, key, runner):
        # Poll outside the write transaction. A pause or cancellation during a slow
        # feed request must still prevent the worker starting.
        with self.connect() as db:
            try:
                snapshot = self.load(db, key)
            except KeyError:
                return
        if snapshot["status"] not in ("pending", "sleeping") or snapshot["due"] > self.clock():
            return
        watching = snapshot.get("watch_path") or snapshot.get("watch_feed")
        observation_error = None
        if watching and not self._limit(snapshot):
            try:
                baseline, observation = observe(snapshot, self.data_root)
            except (OSError, ValueError, KeyError) as exc:
                observation_error = str(exc) or type(exc).__name__
        with self.connect(True) as db:
            try:
                task = self.load(db, key)
            except KeyError:
                return
            if (task["status"] not in ("pending", "sleeping") or task["due"] > self.clock()
                    or task.get("run_number") != snapshot.get("run_number")):
                return
            limit = self._limit(task)
            if limit:
                task.update(status="failed", limit_reached=True)
                self.save(db, task, "Limit", limit)
                return
            if watching:
                if observation_error:
                    count = task.get("monitor_retries", 0) + 1
                    task.update(monitor_retries=count, status="sleeping" if count <= 3 else "blocked")
                    self._schedule(task, 30 * 2 ** min(count - 1, 2))
                    self.save(db, task, "Monitor unavailable", observation_error)
                    return
                task["monitor_retries"] = 0
                if task.get("watch_feed") and "baseline" not in task and not task.get("force_check"):
                    task.update(baseline=baseline, status="sleeping",
                                observation="KoreFeed baseline recorded. Waiting for new incoming entries.",
                                next_action="Check new entries against the requested condition.")
                    self._schedule(task, task["interval"])
                    self.save(db, task, "Watching", task["observation"])
                    return
                task["observation"] = observation
                if ("baseline" in task and baseline == task["baseline"] and not task.get("retries")
                        and not task.get("force_check")):
                    self._schedule(task, task["interval"])
                    task["status"] = "sleeping"
                    db.execute("UPDATE tasks SET status=?, due=?, body=? WHERE id=?",
                               ("sleeping", task["due"], json.dumps(task), key))
                    return
            task["cycles"] += 1
            task["status"]  = "running"
            task["active_since"] = self.clock()
            task["active_seconds"] = task.get("active_seconds", 0)
            self.save(db, task, "Started", task["next_action"])
            attach_operations(db, task)
        before = self._progress(task)
        previous_count = len(task["operations"])
        if task.get("mode") and task["kind"] == "agent":
            def run(current):
                with operation_scope(self, current):
                    return runner(current)
        else:
            run = runner
        status, delay, event, message = evaluate_step(task, run, self.clock)
        self._stop_timer(task)
        with self.connect(True) as db:
            current = self.load(db, key)
            if current.get("run_number") != task.get("run_number"):
                return
            if current["status"] not in ("running", "pausing"):
                if current["status"] == "blocked" and task["tokens_used"] > current.get("tokens_used", 0):
                    interruption = current.get("activity", "")
                    current["prompt_tokens_used"] = task["prompt_tokens_used"]
                    current["completion_tokens_used"] = task["completion_tokens_used"]
                    current["tokens_used"] = task["tokens_used"]
                    self.save(
                        db, current, "Usage recorded",
                        "The interrupted work session returned; token use was recorded. Review remains required. "
                        + interruption,
                    )
                return
            attach_operations(db, task)
            new_operations = task["operations"][previous_count:]
            for op in new_operations:
                if op["status"] in ("uncertain", "pending") or op["summary"].startswith("Explicit permission required"):
                    status, event, message = "blocked", "Review required", op["summary"]
                    task.update(next_action=message, criteria_met=False, completion_evidence="",
                                timeout_review_required=op["status"] in ("uncertain", "pending"))
                    break
            if task["outputs"]:
                task.setdefault("first_output_at", next(op["at"] for op in task["operations"] if "path" in op))
            if watching and not task["retries"] and event == "Checkpoint":
                task["baseline"] = baseline
            task["force_check"] = False
            if (task.get("mode") and task["kind"] == "agent" and status == "sleeping"
                    and task["mode"] != "monitor" and not task["retries"]):
                task["stalls"] = 0 if self._progress(task) != before else task.get("stalls", 0) + 1
                if task["stalls"] == 2:
                    task["next_action"] = "Change approach. No new operation or batch result in two turns. " + task["next_action"]
                if task["stalls"] >= 3:
                    status, event = "blocked", "Review required"
                    message = "No new successful operation or batch result in three turns. Supply a different approach."
                    task["next_action"] = message
            task.pop("operations")
            if current.get("steering_revision") != task.get("steering_revision"):
                task.update(note=current["note"], steering_revision=current["steering_revision"],
                            force_check=True, stalls=0, criteria_met=False)
                if status in ("completed", "sleeping"):
                    status, delay, event = "sleeping", 0, "Redirected"
                    task["next_action"] = "Apply the updated user instructions and recheck the result."
                    message = task["next_action"]
            if status == "sleeping" and current["status"] == "pausing":
                status = "paused"
            if status in ("sleeping", "failed") and (limit := self._limit(task)):
                status, event, message = "failed", "Limit", limit
                task["limit_reached"] = True
            self._schedule(task, delay)
            task["status"] = status
            self.save(db, task, event, message)

