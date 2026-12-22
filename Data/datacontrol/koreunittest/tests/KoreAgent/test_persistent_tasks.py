"""Regression coverage for restart, queue, task controls and agent checkpoints."""
import json
import os
import sys
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

ROOT = Path(os.environ["KORESTACK_ROOT"])
sys.path.insert(0, str(ROOT / "KoreAgent" / "app"))

from agent.tool_runtime import loop  # noqa: E402
from api.routes_tasks import agent_step, register_task_routes  # noqa: E402
from persistent_tasks import (  # noqa: E402
    MAX_AUTOMATIC_RECOVERY_ATTEMPTS,
    PlanItem,
    Step,
    TaskOrganization,
    TaskAttempt,
    TaskRequest,
    TaskStore,
    Unavailable,
    demonstrate,
    task_session_id,
)
from tool_result import ToolCallResult  # noqa: E402


def organization_fixture():
    return TaskOrganization(
        task_summary="Prepare and verify the requested report",
        deliverable="A verified report",
        acceptance_checks=["The report exists and matches the requested criteria"],
        relevant_tools=["file_read", "file_write"],
        tool_strategy="Read the source with file_read, write with file_write, and use an available alternative if needed.",
        working_data_strategy="Store source records and completed summaries in named Working Data collections.",
    ).model_dump()


def exploration_plan_fixture():
    return [
        {
            "id": "approach_a",
            "approach": "Inspect a representative sample",
            "hypothesis": "A sample reveals whether the source has useful detail.",
            "test_method": "Read a bounded sample and measure its content.",
            "success_measure": "The sample contains enough detail to support the requested report.",
            "required_tools": ["file_read"],
        },
        {
            "id": "approach_b",
            "approach": "Search structured source fields",
            "hypothesis": "Structured fields can locate useful records more efficiently.",
            "test_method": "Query candidate fields and verify returned records.",
            "success_measure": "Verified records can support the requested report.",
            "required_tools": ["file_read"],
        },
    ]


def exploration_result(branch_id, outcome):
    return {
        "branch_id": branch_id,
        "verdict": "supported",
        "action": "Tested the assigned approach",
        "outcome": outcome,
        "criteria_fit": "The observed evidence supports the report criteria.",
        "evidence_refs": [{
            "kind": "tool_result",
            "reference": branch_id + "-result",
            "supports": "The observed result of this branch.",
        }],
    }


class PersistentTasks(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.now  = 1000
        self.restart()

    def restart(self):
        self.store = TaskStore(self.root, self.root, lambda: self.now)
        self.store.start()
        app = FastAPI()
        register_task_routes(app, self.store, ROOT / "KoreUI/KoreAgent/ui")
        self.client = TestClient(app)

    def create(self, kind="agent", **options):
        return self.store.create(TaskRequest(objective="Check files", criteria="Report", kind=kind, **options))["id"]

    def legacy_agent(self):
        key = self.create()
        with self.store.connect(True) as db:
            task = self.store.load(db, key)
            task.pop("mode")
            task["initial_state"].pop("mode")
            task["next_action"] = "Organize the task before execution"
            self.store.save(db, task, "Imported", "Existing planning-based task")
        return key

    def test_incremental_history_survives_restart(self):
        key = self.create()
        url = "/api/tasks/" + key
        seq = self.client.get(url).json()["events"][0]["seq"]
        self.assertEqual(self.client.get(url, params={"after": seq}).status_code, 204)
        self.store.control(key, "pause")
        self.restart()
        changes = self.client.get(url, params={"after": seq}).json()
        self.assertEqual(changes["status"], "paused")
        self.assertEqual([item["event"] for item in changes["events"]], ["Pause"])

    def test_dashboard_only_requests_summary_fields(self):
        key = self.create()
        item = self.client.get("/api/tasks?summary=true").json()[0]
        self.assertEqual(item["id"], key)
        self.assertNotIn("plan", item)
        self.assertNotIn("run_history", item)

    def test_long_running_defaults_and_demo_interval(self):
        request = TaskRequest(objective="Research", criteria="Verify the result")
        self.assertEqual(
            (request.interval, request.max_cycles, request.minutes, request.max_total_tokens),
            (5, 500, 1440, 2_000_000),
        )
        agent = self.store.create(request)
        self.assertEqual(
            agent["initial_state"],
            {
                "objective": "Research",
                "criteria": "Verify the result",
                "kind": "agent",
                "interval": 5,
                "max_cycles": 500,
                "minutes": 1440,
                "max_total_tokens": 2_000_000,
                "mode": "auto",
                "deliverable": "",
                "watch_path": "",
                "watch_feed": False,
                "network_id": "",
                "deadline": None,
                "notify": False,
            },
        )
        demo = self.store.create(TaskRequest(
            objective="Test", criteria="Files", kind="demo"
        ))
        self.assertEqual(demo["interval"], 30)
        self.assertEqual(demo["initial_state"]["objective"], "Ten-file persistence test")
        self.assertEqual(demo["initial_state"]["criteria"], "Verify 01.txt through 10.txt and summary.txt")

    def test_file_demo_api_restart_and_uncommitted_file(self):
        result = self.client.post("/api/tasks", json=dict(kind="demo", objective="Test", criteria="Files"))
        self.assertEqual(result.status_code, 201)
        key    = result.json()["id"]
        folder = Path(result.json()["folder"])
        for page in ("/tasks", "/tasks/" + key):
            self.assertIn("Activity history", self.client.get(page).text)
        for _ in range(3):
            self.store.execute(key, None)
            self.now += 30
        original = {p: p.stat().st_mtime_ns for p in folder.iterdir()}
        self.assertEqual(len(original), 3)
        self.restart()
        self.store.execute(key, None)
        self.assertTrue((folder / "04.txt").exists())
        self.now += 30
        with self.store.connect(True) as db:
            task = self.store.load(db, key)
            task.update(status="running", cycles=5)
            self.store.save(db, task, "Started", "File 05")
        demonstrate(task, folder)
        original[folder / "05.txt"] = (folder / "05.txt").stat().st_mtime_ns
        self.restart()
        for _ in range(7):
            self.store.execute(key, None)
            self.now += 30
        detail = self.client.get("/api/tasks/" + key).json()
        self.assertEqual((detail["status"], detail["cycles"], detail["recoveries"]), ("completed", 10, 2))
        self.assertEqual(len((folder / "summary.txt").read_text().splitlines()), 10)
        self.assertEqual(len(list(folder.iterdir())), 11)
        for path, stamp in original.items():
            self.assertEqual(path.stat().st_mtime_ns, stamp)

    def test_controls_and_queue_priority(self):
        key   = self.create()
        url   = "/api/tasks/" + key
        queue = Mock()
        queue.get_state.return_value = {"queue_count": 1}
        self.store.dispatch(queue, None, threading.Event())
        queue.enqueue.assert_not_called()
        queue.get_state.return_value = {"queue_count": 0}
        self.store.dispatch(queue, None, threading.Event())
        self.assertEqual(self.client.post(url + "/pause", json={}).status_code, 200)
        queue.enqueue.call_args.args[2]()
        self.restart()
        self.assertEqual(self.client.get("/api/tasks").json()[0]["status"], "paused")
        self.client.post(url + "/resume", json={"note": "Review first"})
        self.assertEqual(self.store.detail(key)["note"], "Review first")
        self.client.post(url + "/cancel", json={})
        self.restart()
        self.assertEqual(self.client.post(url + "/resume", json={}).status_code, 409)
        self.assertEqual(self.store.detail(key)["status"], "cancelled")

    def test_delete_task_removes_record_and_history_but_keeps_output_files(self):
        key = self.create(kind="demo")
        task = self.store.detail(key)
        artifact = Path(task["folder"]) / "summary.txt"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("Keep generated output", encoding="utf-8")

        response = self.client.delete("/api/tasks/" + key)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"deleted": True})
        self.assertEqual(self.client.get("/api/tasks/" + key).status_code, 404)
        self.assertFalse(any(item["id"] == key for item in self.client.get("/api/tasks").json()))
        self.assertTrue(artifact.exists())
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE task=?", (key,)).fetchone()[0], 0)

    def test_delete_rejects_task_while_execution_or_queue_item_is_active(self):
        key = self.create()
        entered = threading.Event()
        release = threading.Event()

        def runner(task):
            entered.set()
            release.wait(5)
            return Step(status="continue", summary="Made progress", next_action="Continue")

        worker = threading.Thread(target=lambda: self.store.execute(key, runner))
        worker.start()
        self.assertTrue(entered.wait(2))
        with self.assertRaisesRegex(ValueError, "still executing"):
            self.store.delete(key)
        release.set()
        worker.join(2)

        queue = Mock()
        queue.get_state.return_value = {
            "active": None,
            "pending": [{"name": "persistent_" + key}],
        }
        with self.assertRaisesRegex(ValueError, "queued or running"):
            self.store.delete(key, queue)
        self.assertEqual(self.store.detail(key)["status"], "sleeping")

    def test_inspect_actual_report_not_claimed_lengths(self):
        from task_execution import _inspect_files
        task = {"criteria": "at least 5 words"}
        step = SimpleNamespace(attempt=SimpleNamespace(evidence_refs=[SimpleNamespace(kind="file", reference="out.md")]))
        with TemporaryDirectory() as tmp, patch("KoreCommon.datauser_fs.get_datauser_root", return_value=Path(tmp)):
            report = Path(tmp) / "out.md"
            report.write_text("too short", encoding="utf8")
            with self.assertRaisesRegex(ValueError, "measured 2"):
                _inspect_files(task, step)
            report.write_text("## Heading\nA complete report with https://example.test", encoding="utf8")
            result = _inspect_files(task, step)[0]
            self.assertEqual((result["sections"], result["source_urls"]), (1, 1))

    def test_batch_resumes_only_unfinished_ids(self):
        task = self.store.detail(self.legacy_agent())
        session = Mock()
        config = SimpleNamespace(max_iterations=25, resolved_model="test", num_ctx=8192)
        model = Mock()
        def run(task):
            return agent_step(task, session, config, {"status":"ready"}, model, nullcontext)
        for fields in (
            {"organization": {**organization_fixture(), "strategy":"batch"},
             "plan":[{"id":"collect","title":"Collect","status":"in_progress","success_measure":"all"},
                     {"id":"verify","title":"Verify","success_measure":"checked"}]},
            {"batch_items":["ROW_A","ROW_B"]},
            {"batch_results":{"ROW_A":"saved_a"}},
            {"batch_results":{"ROW_B":"saved_b"}},
        ):
            model.return_value = (json.dumps(dict(status="continue", summary=str(list(fields)), next_action="work",
                                                  quality_review="unfinished", **fields)), 1, 1, True, 1)
            self.now = self.store.detail(task["id"])["due"]
            self.store.execute(task["id"], run)
        self.assertIn('pending IDs: ["ROW_B"]', model.call_args.kwargs["user_prompt"])
        self.assertEqual(len(self.store.detail(task["id"])["batch_results"]), 2)

    def test_model_retry_and_continuation(self):
        key      = self.legacy_agent()
        sessions = Mock()
        model    = Mock()
        reviewer = Mock(return_value=SimpleNamespace(
            response='{"verdict":"accept","findings":[]}',
            tool_calls=[],
            prompt_tokens=1,
            completion_tokens=1,
        ))
        dep      = {"status": "degraded"}
        config   = SimpleNamespace(max_iterations=25, resolved_model="test", num_ctx=8192)

        def run(task):
            return agent_step(task, sessions, config, dep, model, nullcontext, reviewer)

        self.store.execute(key, run)
        self.assertEqual(self.store.detail(key)["due"], 1030)
        dep["status"] = "ready"
        self.store.execute(key, run)
        model.assert_not_called()
        self.now += 30
        model.return_value = (
            json.dumps({
                "status": "continue",
                "summary": "Task organized; ready to review A",
                "next_action": "Review A",
                "organization": organization_fixture(),
                "exploration_plan": exploration_plan_fixture(),
                "plan": [
                    {
                        "id": "review",
                        "title": "Review A",
                        "status": "in_progress",
                        "success_measure": "A checked",
                        "depends_on": [],
                        "required_tools": ["file_read"],
                        "work_product": "Recorded notes about A",
                    },
                    {
                        "id": "check",
                        "title": "Check B",
                        "status": "pending",
                        "success_measure": "B checked",
                        "depends_on": ["review"],
                        "required_tools": ["file_read"],
                        "work_product": "Recorded notes about B",
                    },
                ],
                "attempt": {
                    "approach": "Organize before inspecting source A",
                    "alternatives_considered": ["Start with source A", "Search for another source first"],
                    "selection_rationale": "A dependency-aware plan prevents work from skipping verification.",
                    "action": "Mapped the deliverable, tools, Working Data, and plan.",
                    "outcome": "The first ready step is Review A.",
                    "lesson": "Execute the plan one ready step at a time.",
                    "evidence_refs": [],
                },
                "quality_review": "The task is organized; no deliverable work has started.",
                "criteria_met": False,
                "completion_evidence": "",
                "unmet_criteria": ["Complete and verify the report"],
            }),
            1, 1, True, 1,
        )
        self.now = self.store.detail(key)["due"]
        self.store.execute(key, run)
        organized_task = self.store.detail(key)
        self.assertEqual(organized_task["organization"]["deliverable"], "A verified report")
        self.assertEqual(organized_task["plan"][1]["depends_on"], ["review"])
        organization_prompt = model.call_args_list[0].kwargs["user_prompt"]
        self.assertIn("planning-only organization phase", organization_prompt)
        self.assertNotIn('"status":"completed"', organization_prompt)
        self.assertIn("Inspect the active tool schemas", organization_prompt)
        self.assertIn("Working Data strategy", organization_prompt)
        self.assertIn("pass/fail check", organization_prompt)
        self.assertIn("two or three materially distinct", organization_prompt)
        self.assertEqual(len(organized_task["exploration_plan"]), 2)
        self.restart()
        self.store.control(key, "run")
        for branch in organized_task["exploration_plan"]:
            model.return_value = (
                json.dumps({
                    "status": "continue",
                    "summary": "Explored " + branch["id"],
                    "next_action": "Compare completed approaches",
                    "exploration_result": exploration_result(
                        branch["id"], "Evidence collected for " + branch["id"]
                    ),
                    "attempt": {
                        "approach": branch["approach"],
                        "alternatives_considered": ["Try a different query", "Inspect a smaller sample"],
                        "selection_rationale": "This test directly measures the branch success criterion.",
                        "action": "Tested " + branch["approach"],
                        "outcome": "Evidence collected.",
                        "lesson": "Compare the measured evidence across branches.",
                        "evidence_refs": [],
                    },
                    "quality_review": "The branch result is bounded and has evidence.",
                    "criteria_met": False,
                    "completion_evidence": "",
                    "unmet_criteria": ["Complete and verify the report"],
                }),
                1, 1, True, 1,
            )
            self.now = self.store.detail(key)["due"]
            self.store.execute(key, run)
        self.assertEqual(len(self.store.detail(key)["exploration_results"]), 2)
        used_sessions = [
            call.args[0] for call in sessions.kc_ensure_conversation.call_args_list
        ]
        self.assertIn("task_" + key + "_branch_approach_a", used_sessions)
        self.assertIn("task_" + key + "_branch_approach_b", used_sessions)
        model.return_value = (
            json.dumps({
                "status": "continue",
                "summary": "Compared the evidence and selected an approach",
                "next_action": "Complete the report using approach_a",
                "exploration_decision": {
                    "selected_branch_id": "approach_a",
                    "comparison": "Approach A produced stronger direct evidence.",
                    "selection_rationale": "Its measured result best covers the requested report.",
                },
                "attempt": {
                    "approach": "Compare the branch evidence",
                    "alternatives_considered": ["Select approach A", "Select approach B"],
                    "selection_rationale": "Approach A best fits the recorded evidence.",
                    "action": "Compared both branch reports",
                    "outcome": "Approach A is the best-supported option.",
                    "lesson": "Proceed using the selected approach.",
                    "evidence_refs": [],
                },
                "quality_review": "Both branch results were compared against the criteria.",
                "criteria_met": False,
                "completion_evidence": "",
                "unmet_criteria": ["Complete and verify the report"],
            }),
            1, 1, True, 1,
        )
        self.now = self.store.detail(key)["due"]
        self.store.execute(key, run)
        selected_task = self.store.detail(key)
        self.assertEqual(
            (selected_task["status"], selected_task["exploration_decision"], model.call_count),
            ("sleeping", {
                "selected_branch_id": "approach_a",
                "comparison": "Approach A produced stronger direct evidence.",
                "selection_rationale": "Its measured result best covers the requested report.",
            }, 4),
            repr(selected_task),
        )
        self.restart()
        persisted_task = self.store.detail(key)
        self.assertEqual(len(persisted_task["exploration_results"]), 2)
        self.assertEqual(persisted_task["exploration_plan"][1]["id"], "approach_b")
        self.assertEqual(
            persisted_task["exploration_decision"]["selected_branch_id"], "approach_a"
        )
        model.return_value = (
            '{"status":"completed","summary":"Both verified","criteria_met":true,'
            '"completion_evidence":"Verified A and B","unmet_criteria":[],"quality_review":"Both checked",'
            '"attempt":{"approach":"Verify selected sources","alternatives_considered":["Recheck source A","Check source B"],'
            '"selection_rationale":"Cross-checking both sources best tests the criteria",'
            '"action":"Verify A and B","outcome":"Both verified","lesson":"Selection is complete","evidence_refs":[]},'
            '"plan":[{"id":"review","title":"Review A","status":"completed","success_measure":"A checked","evidence":"A reviewed"},'
            '{"id":"check","title":"Check B","status":"completed","success_measure":"B checked","evidence":"B checked"}]}',
            1, 1, True, 1,
        )
        self.now = self.store.detail(key)["due"]
        self.store.execute(key, run)
        self.now = self.store.detail(key)["due"]
        self.store.execute(key, run)
        self.assertIn("A verified report", model.call_args.kwargs["user_prompt"])
        self.assertEqual(model.call_count, 5)
        reviewer.assert_called_once()
        self.assertIsNone(reviewer.call_args.kwargs["tools"])
        self.assertEqual(self.store.detail(key)["status"], "completed")

    def test_reopen_completed_task_starts_fresh_run_and_preserves_history(self):
        key = self.create(minutes=1)
        self.store.execute(key, lambda task: Step(
            status="completed", summary="First run complete", criteria_met=True,
            reviewer_verdict="accepted",
            completion_evidence="Verified the first run",
            quality_review="Reviewed the first run",
            plan=[
                PlanItem(id="do", title="Do work", status="completed",
                         success_measure="Work is done", evidence="Work completed"),
                PlanItem(id="verify", title="Verify work", status="completed",
                         success_measure="Result is checked", evidence="Result checked"),
            ],
            attempt=TaskAttempt(
                approach="Approach A",
                alternatives_considered=["Approach B", "Approach C"],
                selection_rationale="Approach A best satisfies the success criteria.",
                action="Complete the work",
                outcome="First run complete",
                lesson="Preserve the verified result",
            ),
            organization=TaskOrganization.model_validate(organization_fixture()),
            exploration_plan=exploration_plan_fixture(),
            exploration_result=exploration_result("approach_a", "Approach A produced evidence."),
            exploration_decision={
                "selected_branch_id": "approach_a",
                "comparison": "Approach A had the strongest evidence.",
                "selection_rationale": "It directly satisfied the first run's criteria.",
            },
        ))
        with self.store.connect(True) as db:
            changed = self.store.load(db, key)
            changed.update(
                objective="Changed objective",
                criteria="Changed criteria",
                interval=19,
                max_cycles=12,
                minutes=2,
                max_total_tokens=10_000,
            )
            self.store.save(db, changed, "Edited", "Current setup changed after creation")
        original = self.store.detail(key)
        initial = original["initial_state"]
        self.restart()
        self.now += 30

        response = self.client.post(
            "/api/tasks/" + key + "/reopen",
            json={"note": "Include story summaries this time"},
        )
        self.assertEqual(response.status_code, 200)
        reopened = response.json()
        self.assertEqual(
            (reopened["status"], reopened["run_number"], reopened["cycles"], reopened["retries"]),
            ("pending", 2, 0, 0),
        )
        self.assertEqual(reopened["summary"], "")
        self.assertEqual(reopened["next_action"], "Start the first verifiable action")
        self.assertEqual(reopened["plan"], [])
        self.assertEqual(reopened["attempts"], [])
        self.assertEqual(reopened["quality_review"], "")
        self.assertEqual(reopened["objective"], initial["objective"])
        self.assertEqual(reopened["criteria"], initial["criteria"])
        self.assertEqual(reopened["interval"], initial["interval"])
        self.assertEqual(reopened["max_cycles"], initial["max_cycles"])
        self.assertEqual(reopened["minutes"], initial["minutes"])
        self.assertEqual(reopened["max_total_tokens"], initial["max_total_tokens"])
        self.assertEqual(reopened["initial_state"], initial)
        self.assertEqual(reopened["run_history"][0]["run_setup"]["objective"], "Changed objective")
        self.assertEqual(reopened["run_history"][0]["plan"][0]["title"], "Do work")
        self.assertEqual(reopened["run_history"][0]["attempts"][0]["approach"], "Approach A")
        self.assertEqual(reopened["run_history"][0]["exploration_plan"][0]["id"], "approach_a")
        self.assertEqual(
            reopened["run_history"][0]["exploration_results"][0]["branch_id"], "approach_a"
        )
        self.assertEqual(
            reopened["run_history"][0]["exploration_decision"]["selected_branch_id"], "approach_a"
        )
        self.assertEqual(reopened["note"], "Include story summaries this time")
        self.assertEqual(reopened["created"], original["created"])
        self.assertEqual(reopened["run_started"], self.now)
        self.assertEqual(
            [event["event"] for event in self.store.detail(key)["events"][:2]],
            ["Re-tried from start", "Edited"],
        )

        self.store.execute(key, lambda task: Step(
            status="completed", summary="Second run complete", criteria_met=True,
            reviewer_verdict="accepted",
            completion_evidence="Verified the second run",
        ))
        current = self.store.detail(key)
        self.assertEqual(
            (current["status"], current["cycles"], current["summary"]),
            ("completed", 1, "Second run complete"),
        )

    def test_blocked_task_can_retry_with_revised_saved_setup(self):
        key = self.create()
        with self.store.connect(True) as db:
            task = self.store.load(db, key)
            task.update(
                status="blocked",
                cycles=8,
                summary="The source articles could not be retrieved.",
                tokens_used=1234,
            )
            self.store.save(db, task, "Blocked", "Automatic recovery exhausted")

        objective = "Select the 10 best AINews results and write original 300-word summaries."
        criteria = "Valid HTML with 10 unique summaries, each grounded in its linked source; report unavailable sources."
        response = self.client.post(
            "/api/tasks/" + key + "/reopen",
            json={
                "objective": objective,
                "criteria": criteria,
                "note": "Use AINews only; do not use general web search.",
            },
        )

        self.assertEqual(response.status_code, 200)
        retried = response.json()
        self.assertEqual((retried["status"], retried["run_number"], retried["cycles"]), ("pending", 2, 0))
        self.assertEqual((retried["objective"], retried["criteria"]), (objective, criteria))
        self.assertEqual(retried["initial_state"]["objective"], objective)
        self.assertEqual(retried["initial_state"]["criteria"], criteria)
        self.assertEqual(retried["note"], "Use AINews only; do not use general web search.")
        self.assertEqual(retried["tokens_used"], 0)
        self.assertEqual(retried["run_history"][0]["status"], "blocked")
        self.assertEqual(retried["run_history"][0]["run_setup"]["objective"], "Check files")
        self.assertEqual(retried["run_history"][0]["summary"], "The source articles could not be retrieved.")

    def test_agent_reopen_uses_a_new_conversation(self):
        sessions = Mock()
        sessions.kc_ensure_conversation.return_value = object()
        model = Mock(return_value=(
            '{"status":"completed","summary":"Done","criteria_met":true,'
            '"completion_evidence":"Verified the result","unmet_criteria":[],"quality_review":"Checked",'
            '"attempt":{"approach":"Verify output","alternatives_considered":["Check source","Check format"],'
            '"selection_rationale":"Checking the source and output format gives direct coverage",'
            '"action":"Verify output","outcome":"Output is valid","lesson":"Checks passed","evidence_refs":[]},'
            '"plan":[{"id":"do","title":"Do work","status":"completed","success_measure":"Work done","evidence":"Done"},'
            '{"id":"verify","title":"Verify work","status":"completed","success_measure":"Result checked","evidence":"Checked"}]}',
            1, 1, True, 1,
        ))
        reviewer = Mock(return_value=SimpleNamespace(
            response='{"verdict":"accept","findings":[]}',
            tool_calls=[],
            prompt_tokens=1,
            completion_tokens=1,
        ))
        task = {
            "id": "task-id",
            "run_number": 2,
            "objective": "Check files",
            "criteria": "Report",
            "note": "",
            "summary": "",
            "next_action": "Perform the first step",
            "cycles": 1,
            "max_cycles": 50,
            "organization": organization_fixture(),
            "exploration_plan": exploration_plan_fixture(),
            "exploration_results": [
                exploration_result("approach_a", "Approach A evidence"),
                exploration_result("approach_b", "Approach B evidence"),
            ],
            "exploration_decision": {
                "selected_branch_id": "approach_a",
                "comparison": "Approach A is better supported.",
                "selection_rationale": "It directly satisfies the report criteria.",
            },
        }
        config = SimpleNamespace(max_iterations=25, resolved_model="test", num_ctx=8192)

        agent_step(task, sessions, config, {"status": "ready"}, model, nullcontext, reviewer)

        sessions.kc_ensure_conversation.assert_called_once_with("task_task-id_run_2")
        self.assertEqual(model.call_args.kwargs["bound_session_id"], "task_task-id_run_2")
        self.assertEqual(model.call_args.kwargs["config"].max_iterations, 25)
        self.assertEqual(config.max_iterations, 25)

    def test_legacy_reopen_captures_current_setup_as_initial_state(self):
        key = self.create(max_total_tokens=50_000)
        with self.store.connect(True) as db:
            task = self.store.load(db, key)
            task.pop("initial_state")
            task.update(
                status="failed",
                objective="Legacy objective",
                criteria="Legacy criteria",
                interval=17,
            )
            self.store.save(db, task, "Failed", "Legacy task needs a retry")

        reopened = self.store.control(key, "reopen")

        self.assertEqual(reopened["status"], "pending")
        self.assertEqual(reopened["objective"], "Legacy objective")
        self.assertEqual(reopened["criteria"], "Legacy criteria")
        self.assertEqual(reopened["interval"], 17)
        self.assertEqual(reopened["initial_state"]["objective"], "Legacy objective")
        self.assertEqual(reopened["initial_state"]["criteria"], "Legacy criteria")
        self.assertEqual(reopened["initial_state"]["interval"], 17)

    def test_exploration_branch_uses_isolated_session_and_round_budget(self):
        sessions = Mock()
        sessions.kc_ensure_conversation.return_value = object()
        branch_result = exploration_result("approach_a", "The sample contained useful detail.")
        model = Mock(return_value=(
            json.dumps({
                "status": "continue",
                "summary": "Explored the representative sample",
                "next_action": "Compare the branch evidence",
                "exploration_result": branch_result,
                "attempt": {
                    "approach": "Inspect a representative sample",
                    "alternatives_considered": ["Query structured fields", "Sample another source"],
                    "selection_rationale": "A bounded sample directly tests the branch hypothesis.",
                    "action": "Read the sample",
                    "outcome": "The sample contained useful detail.",
                    "lesson": "Compare this result with the structured-field search.",
                    "evidence_refs": [],
                },
                "quality_review": "The measured sample supports the branch conclusion.",
                "criteria_met": False,
                "completion_evidence": "",
                "unmet_criteria": ["Complete the report"],
            }),
            1, 1, True, 1,
        ))
        task = {
            "id": "task-id",
            "run_number": 1,
            "kind": "agent",
            "objective": "Prepare the report",
            "criteria": "Use verified useful detail",
            "note": "",
            "summary": "Private findings from another branch",
            "last_valid_summary": "Private findings from another branch",
            "next_action": "Explore approach_a",
            "cycles": 2,
            "max_cycles": 50,
            "retries": 0,
            "organization": organization_fixture(),
            "exploration_plan": exploration_plan_fixture(),
            "exploration_results": [],
            "exploration_decision": None,
            "plan": [
                PlanItem(id="research", title="Research", status="in_progress",
                         success_measure="Find useful details").model_dump(),
                PlanItem(id="verify", title="Verify", success_measure="Details are supported").model_dump(),
            ],
        }
        config = SimpleNamespace(max_iterations=25, resolved_model="test", num_ctx=8192)

        step = agent_step(
            task, sessions, config, {"status": "ready"}, model, nullcontext
        )

        self.assertEqual(step.exploration_result.branch_id, "approach_a")
        self.assertEqual(task_session_id(task), "task_task-id_branch_approach_a")
        sessions.kc_ensure_conversation.assert_called_once_with("task_task-id_branch_approach_a")
        self.assertEqual(model.call_args.kwargs["bound_session_id"], "task_task-id_branch_approach_a")
        self.assertEqual(model.call_args.kwargs["config"].max_iterations, 8)
        prompt = model.call_args.kwargs["user_prompt"]
        self.assertNotIn("Private findings from another branch", prompt)
        self.assertNotIn('"id": "approach_b"', prompt)
        prompt = model.call_args.kwargs["user_prompt"]
        existing_prompt_contract = (
            "Treat the note as additional success criteria",
            "Treat the objective, criteria and note as pass/fail requirements",
            "Only claim completion after checking every criterion",
            "Treat tool errors as feedback",
            "After two failed attempts at one approach, switch methods",
            "For large datasets, use structured data or Working Data tools",
            "Never invent or reconstruct dataset contents",
            "fetch the remaining records in bounded batches",
            "For file deliverables, do not write placeholders or partial content",
            "Gather and validate all required content first, draft to a separate path",
            "criteria_met",
            "do not write placeholders",
            "alternatives_considered",
            "quality_review",
            "selection_rationale",
            "status MUST be exactly one of pending, in_progress, completed, blocked, skipped",
            "evidence_refs MUST be a list of objects",
            "completion_evidence MUST always be a JSON string",
            "Never mark partial output completed",
            '"kind":"record","reference":"exact record ID","supports":"which claim this record supports"',
        )
        for requirement in existing_prompt_contract:
            with self.subTest(requirement=requirement):
                self.assertIn(requirement, prompt)
        self.assertNotIn("planning-only organization phase", prompt)

    def test_agent_failure_preserves_checkpoint_and_schedules_recovery(self):
        sessions = Mock()
        sessions.kc_ensure_conversation.return_value = object()
        model = Mock(return_value=("", 1, 1, False, 1))
        task = {
            "id": "task-id",
            "run_number": 2,
            "objective": "Check files",
            "criteria": "Report",
            "note": "",
            "summary": "Retrieved 50 records",
            "next_action": "Perform the first step",
            "cycles": 1,
            "max_cycles": 50,
        }

        config = SimpleNamespace(max_iterations=25)
        step = agent_step(
            task,
            sessions,
            config,
            {"status": "ready"},
            model,
            nullcontext,
        )

        self.assertEqual(step.status, "continue")
        self.assertTrue(step.retryable)
        self.assertIn("Retrieved 50 records", step.summary)
        self.assertIn("no final response", step.summary)
        self.assertIn("different approach", step.next_action)

    def test_initial_agent_checkpoint_requires_organization(self):
        sessions = Mock()
        sessions.kc_ensure_conversation.return_value = object()
        model = Mock(return_value=(
            json.dumps({
                "status": "continue",
                "summary": "A task plan is ready",
                "next_action": "Review source A",
                "plan": [
                    {"id": "review", "title": "Review source A", "status": "in_progress",
                     "success_measure": "Source A checked"},
                    {"id": "verify", "title": "Verify report", "status": "pending",
                     "success_measure": "Report meets criteria"},
                ],
                "attempt": {
                    "approach": "Start with source A",
                    "alternatives_considered": ["Start with source B", "Search another source"],
                    "selection_rationale": "Source A is the most direct input.",
                    "action": "Created a plan",
                    "outcome": "The plan has two steps.",
                    "lesson": "Start with source A.",
                    "evidence_refs": [],
                },
                "quality_review": "The plan has not verified the report.",
                "criteria_met": False,
                "completion_evidence": "",
                "unmet_criteria": ["Verify the report"],
            }),
            1, 1, True, 1,
        ))
        task = {
            "id": "task-id",
            "objective": "Check files",
            "criteria": "Report",
            "note": "",
            "summary": "",
            "next_action": "Organize the task before execution",
            "cycles": 1,
            "max_cycles": 50,
        }

        step = agent_step(
            task,
            sessions,
            SimpleNamespace(max_iterations=25),
            {"status": "ready"},
            model,
            nullcontext,
        )

        self.assertTrue(step.retryable)
        self.assertIn("omitted the task organization", step.summary)

    def test_plan_rejects_dependency_cycles(self):
        sessions = Mock()
        sessions.kc_ensure_conversation.return_value = object()
        model = Mock(return_value=(
            json.dumps({
                "status": "continue",
                "summary": "Plan drafted",
                "next_action": "Start task",
                "organization": organization_fixture(),
                "exploration_plan": exploration_plan_fixture(),
                "plan": [
                    {"id": "first", "title": "First", "status": "pending",
                     "success_measure": "First complete", "depends_on": ["second"]},
                    {"id": "second", "title": "Second", "status": "pending",
                     "success_measure": "Second complete", "depends_on": ["first"]},
                ],
                "attempt": {
                    "approach": "Organize the task",
                    "alternatives_considered": ["Start immediately", "Plan dependencies first"],
                    "selection_rationale": "Dependencies make execution order explicit.",
                    "action": "Drafted a dependency graph",
                    "outcome": "The graph contains a cycle.",
                    "lesson": "Remove the cycle before execution.",
                    "evidence_refs": [],
                },
                "quality_review": "The plan cannot be executed because of a cycle.",
                "criteria_met": False,
                "completion_evidence": "",
                "unmet_criteria": ["Create an executable plan"],
            }),
            1, 1, True, 1,
        ))
        task = {
            "id": "task-id",
            "objective": "Check files",
            "criteria": "Report",
            "note": "",
            "summary": "",
            "next_action": "Organize the task before execution",
            "cycles": 1,
            "max_cycles": 50,
        }

        step = agent_step(
            task,
            sessions,
            SimpleNamespace(max_iterations=25),
            {"status": "ready"},
            model,
            nullcontext,
        )

        self.assertTrue(step.retryable)
        self.assertIn("dependency cycle", step.summary)

    def test_malformed_agent_checkpoint_schedules_recovery(self):
        sessions = Mock()
        sessions.kc_ensure_conversation.return_value = object()
        model = Mock(return_value=("not JSON", 1, 1, True, 1))
        task = {
            "id": "task-id",
            "run_number": 2,
            "objective": "Check files",
            "criteria": "Report",
            "note": "",
            "next_action": "Select the best 10",
            "cycles": 2,
            "max_cycles": 50,
            "last_valid_summary": "Retrieved 50 records",
            "summary": (
                "Previous checkpoint: Previous checkpoint: Latest cycle did not return a usable "
                "checkpoint: old validation error"
            ),
        }

        step = agent_step(
            task,
            sessions,
            SimpleNamespace(max_iterations=25),
            {"status": "ready"},
            model,
            nullcontext,
        )

        self.assertEqual(step.status, "continue")
        self.assertTrue(step.retryable)
        self.assertIn("Retrieved 50 records", step.summary)
        self.assertIn("Invalid agent checkpoint", step.summary)
        self.assertEqual(step.summary.count("Last valid checkpoint:"), 1)
        self.assertNotIn("Previous checkpoint: Previous checkpoint:", step.summary)
        self.assertEqual(model.call_args.kwargs["config"].max_iterations, 12)
        self.assertIn("old validation error", model.call_args.kwargs["user_prompt"])

    def test_invalid_checkpoint_reports_exact_schema_fields_for_recovery(self):
        sessions = Mock()
        sessions.kc_ensure_conversation.return_value = object()
        reply = (
            '{"status":"continue","summary":"Partial progress","next_action":"Continue",'
            '"plan":[{"id":"work","title":"Work","status":"active","success_measure":"Done","evidence":""},'
            '{"id":"verify","title":"Verify","status":"pending","success_measure":"Checked","evidence":""}],'
            '"attempt":{"approach":"Inspect records","alternatives_considered":["A","B"],'
            '"selection_rationale":"A was selected","action":"Inspect","outcome":"Partial",'
            '"lesson":"Fetch more","evidence_refs":["dataset ref"]},'
            '"quality_review":"Incomplete","criteria_met":false,"completion_evidence":null,'
            '"unmet_criteria":["Inspect all records"]}'
        )
        model = Mock(return_value=(reply, 1, 1, True, 1))
        task = {
            "id": "task-id",
            "run_number": 2,
            "objective": "Check files",
            "criteria": "Report",
            "note": "",
            "summary": "",
            "next_action": "Choose a first step",
            "cycles": 1,
            "max_cycles": 50,
        }

        step = agent_step(
            task,
            sessions,
            SimpleNamespace(max_iterations=25),
            {"status": "ready"},
            model,
            nullcontext,
        )

        self.assertTrue(step.retryable)
        self.assertIn("completion_evidence:", step.summary)
        self.assertIn("plan.0.status:", step.summary)
        self.assertIn("attempt.evidence_refs.0:", step.summary)
        self.assertEqual((step.prompt_tokens, step.completion_tokens), (1, 1))

    def test_retryable_agent_failures_get_bounded_automatic_recovery(self):
        key = self.create()
        self.store.execute(key, lambda task: Step(
            status="continue", summary="Retrieved 50 records", next_action="Select the best 10"
        ))

        for attempt in range(1, MAX_AUTOMATIC_RECOVERY_ATTEMPTS + 2):
            self.now = self.store.detail(key)["due"]
            self.store.execute(key, lambda task: Step(
                status="continue",
                summary=f"Failed checkpoint {attempt}",
                next_action="Inspect the previous cycle and try a different method",
                retryable=True,
            ))
            task = self.store.detail(key)
            self.assertEqual(task["last_valid_summary"], "Retrieved 50 records")
            if attempt <= MAX_AUTOMATIC_RECOVERY_ATTEMPTS:
                self.assertEqual(task["status"], "sleeping")
                self.assertEqual(task["retries"], attempt)
                self.assertEqual(task["events"][0]["event"], "Retry")
            else:
                self.assertEqual(task["status"], "blocked")
                self.assertEqual(task["retries"], attempt)
                self.assertEqual(task["events"][0]["event"], "Review required")

    def test_plan_and_attempt_history_are_durable(self):
        key = self.create()
        plan = [
            PlanItem(id="discover", title="Discover candidates", status="in_progress",
                     success_measure="Find relevant items"),
            PlanItem(id="verify", title="Verify candidates", success_measure="Check sources"),
        ]
        attempt = TaskAttempt(
            approach="Search existing records",
            alternatives_considered=["Search another feed", "Use web research"],
            selection_rationale="Existing records are fastest to inspect before expanding the search.",
            action="Review feed results",
            outcome="Found six candidates",
            lesson="Broaden sources for more coverage",
            evidence_refs=[{
                "kind": "record",
                "reference": "feed-item-17",
                "supports": "Contains the article's source URL and publication date",
            }],
        )

        self.store.execute(key, lambda task: Step(
            status="continue",
            summary="Found six candidates",
            next_action="Broaden sources",
            plan=plan,
            attempt=attempt,
            quality_review="The first search is useful but incomplete.",
        ))
        self.now = self.store.detail(key)["due"]
        revised_plan = [
            PlanItem(id="discover", title="Discover candidates", status="completed",
                     success_measure="Find relevant items", evidence="Six candidates found"),
            PlanItem(id="verify", title="Verify candidates", status="in_progress",
                     success_measure="Check source quality"),
        ]
        self.store.execute(key, lambda task: Step(
            status="continue",
            summary="Broadened the search and started verification",
            next_action="Check source quality",
            plan=revised_plan,
            attempt=TaskAttempt(
                approach="Search another feed",
                alternatives_considered=["Search saved records", "Use web research"],
                selection_rationale="A separate feed is more likely to add coverage than repeating the first query.",
                action="Compare six candidate sources",
                outcome="Started source checks",
                lesson="Prioritize candidates with full text",
            ),
            quality_review="The new sources broaden coverage; verification remains open.",
        ))

        task = self.store.detail(key)
        self.assertEqual(len(task["plan"]), 2)
        self.assertEqual([revision["cycle"] for revision in task["plan_history"]], [1, 2])
        self.assertEqual(task["attempts"][0]["approach"], "Search existing records")
        self.assertEqual(task["attempts"][1]["approach"], "Search another feed")
        self.assertEqual(task["attempts"][0]["alternatives_considered"], ["Search another feed", "Use web research"])
        self.assertEqual(task["attempts"][0]["evidence_refs"][0]["reference"], "feed-item-17")
        self.assertIn("verification remains open", task["quality_review"])

    def test_attempt_alternatives_must_be_distinct_nonempty_and_explain_selection(self):
        required = dict(
            approach="Search one source",
            selection_rationale="It is the most direct route to evidence.",
            action="Search",
            outcome="Found a record",
            lesson="Verify the record",
        )
        with self.assertRaises(ValidationError):
            TaskAttempt(alternatives_considered=["Search A", " search a "], **required)
        with self.assertRaises(ValidationError):
            TaskAttempt(alternatives_considered=[" ", "Search B"], **required)
        with self.assertRaises(ValidationError):
            TaskAttempt(alternatives_considered=["Search A"], **required)

    def test_structured_plan_change_counts_as_progress(self):
        key = self.create()
        first_plan = [
            PlanItem(id="discover", title="Discover", success_measure="Find candidates"),
            PlanItem(id="verify", title="Verify", success_measure="Check candidates"),
        ]
        self.store.execute(key, lambda task: Step(
            status="continue", summary="Working", next_action="Continue verification", plan=first_plan
        ))
        self.now = self.store.detail(key)["due"]
        revised_plan = [
            PlanItem(id="discover", title="Discover", status="completed",
                     success_measure="Find candidates", evidence="Three candidates found"),
            PlanItem(id="verify", title="Verify", status="in_progress",
                     success_measure="Check candidates"),
        ]
        self.store.execute(key, lambda task: Step(
            status="continue", summary="Working", next_action="Continue verification", plan=revised_plan
        ))
        self.assertEqual(self.store.detail(key)["status"], "sleeping")
        self.assertEqual(self.store.detail(key)["plan"][0]["status"], "completed")

    def test_token_budget_stops_additional_cycles_and_persists_usage(self):
        key = self.create(max_total_tokens=10_000)
        self.store.execute(key, lambda task: Step(
            status="continue",
            summary="Made progress",
            next_action="Continue",
            prompt_tokens=9_000,
            completion_tokens=1_000,
        ))
        task = self.store.detail(key)
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["tokens_used"], 10_000)
        self.assertEqual(task["events"][0]["event"], "Limit")

    def test_legacy_task_without_token_budget_keeps_its_existing_limits(self):
        key = self.create()
        with self.store.connect(True) as db:
            task = self.store.load(db, key)
            task.pop("max_total_tokens")
            task.pop("tokens_used")
            self.store.save(db, task, "Legacy", "Existing task without a token limit")

        self.store.execute(key, lambda task: Step(
            status="continue",
            summary="Made progress",
            next_action="Continue",
            prompt_tokens=2_000_001,
        ))
        task = self.store.detail(key)
        self.assertEqual(task["status"], "sleeping")
        self.assertNotIn("max_total_tokens", task)
        self.assertEqual(task["tokens_used"], 2_000_001)

    def test_timeout_marks_blocked_and_requires_review_before_resume(self):
        key = self.create()
        entered = threading.Event()
        release = threading.Event()

        def runner(task):
            entered.set()
            release.wait(5)
            return Step(
                status="continue", summary="Partial work", next_action="Inspect results",
                prompt_tokens=100, completion_tokens=20,
            )

        worker = threading.Thread(target=lambda: self.store.execute(key, runner))
        worker.start()
        self.assertTrue(entered.wait(2))
        self.store.mark_interrupted(key, "timeout")
        release.set()
        worker.join(2)
        task = self.store.detail(key)
        self.assertEqual(task["status"], "blocked")
        self.assertTrue(task["timeout_review_required"])
        self.assertIn("may continue in the background", task["activity"])
        self.assertEqual(task["tokens_used"], 120)
        response = self.client.post("/api/tasks/" + key + "/resume", json={})
        self.assertEqual(response.status_code, 409)
        resumed = self.client.post(
            "/api/tasks/" + key + "/resume",
            json={"note": "Reviewed the log and output folder; safe to continue."},
        )
        self.assertEqual(resumed.status_code, 200)
        self.assertFalse(resumed.json()["timeout_review_required"])

    def test_separate_reviewer_rejects_completion_and_saves_findings(self):
        key = self.legacy_agent()
        sessions = Mock()
        sessions.kc_ensure_conversation.return_value = object()
        checkpoint = (
            '{"status":"completed","summary":"Completed the report","criteria_met":true,'
            '"reviewer_verdict":"accepted","reviewer_findings":[],'
            '"completion_evidence":"The report file was created","unmet_criteria":[],"quality_review":"Looks good",'
            '"attempt":{"approach":"Write the report","alternatives_considered":["Use a table","Use prose"],'
            '"selection_rationale":"Prose supports the requested detail",'
            '"action":"Write report","outcome":"Report created","lesson":"Check content next","evidence_refs":[]},'
            '"plan":[{"id":"write","title":"Write report","status":"completed","success_measure":"Report exists","evidence":"File exists"},'
            '{"id":"verify","title":"Verify report","status":"completed","success_measure":"Meets criteria","evidence":"Checked file"}]}'
        )
        orchestrate = Mock(return_value=(checkpoint, 10, 20, True, 1))
        reviewer = Mock(return_value=SimpleNamespace(
            response='{"verdict":"revise","findings":["The report contents were not measured against the requested length."]}',
            tool_calls=[],
            prompt_tokens=3,
            completion_tokens=5,
        ))
        config = SimpleNamespace(max_iterations=25, resolved_model="test", num_ctx=8192)
        def run(task):
            task["organization"] = organization_fixture()
            task["exploration_plan"] = exploration_plan_fixture()
            task["exploration_results"] = [
                exploration_result("approach_a", "Approach A evidence"),
                exploration_result("approach_b", "Approach B evidence"),
            ]
            task["exploration_decision"] = {
                "selected_branch_id": "approach_a",
                "comparison": "Approach A is better supported.",
                "selection_rationale": "It directly satisfies the report criteria.",
            }
            return agent_step(
                task, sessions, config, {"status": "ready"}, orchestrate, nullcontext, reviewer
            )

        self.store.execute(key, run)
        task = self.store.detail(key)
        self.assertEqual(task["status"], "sleeping")
        self.assertEqual(task["reviewer_verdict"], "rejected")
        self.assertIn("requested length", task["reviewer_findings"][0])
        self.assertEqual(task["review_history"][0]["verdict"], "rejected")
        self.assertEqual(task["tokens_used"], 38)
        self.assertEqual(task["plan"][-1]["status"], "in_progress")
        self.assertIn("re-verify completion", task["next_action"])
        self.assertIsNone(reviewer.call_args.kwargs["tools"])

    def test_completion_with_unfinished_plan_is_rejected(self):
        key = self.create()
        self.store.execute(key, lambda task: Step(
            status="completed",
            summary="The result is ready",
            criteria_met=True,
            completion_evidence="The output file exists",
            plan=[
                PlanItem(id="write", title="Write output", status="completed",
                         success_measure="Output exists", evidence="File exists"),
                PlanItem(id="review", title="Review output", status="pending",
                         success_measure="Output meets criteria"),
            ],
        ))

        task = self.store.detail(key)
        self.assertEqual(task["status"], "sleeping")
        self.assertFalse(task["criteria_met"])
        self.assertIn("Complete remaining plan steps", task["unmet_criteria"][0])
        self.assertEqual(task["next_action"], "Complete plan step: Review output")

    def test_empty_final_model_response_returns_tool_result_fallback(self):
        responses = [
            SimpleNamespace(
                response="",
                message={"content": ""},
                tool_calls=[{
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "probe_tool", "arguments": "{}"},
                }],
                prompt_tokens=1,
                completion_tokens=1,
                tokens_per_second=1.0,
            ),
            SimpleNamespace(
                response="",
                message={"content": ""},
                tool_calls=[],
                prompt_tokens=1,
                completion_tokens=1,
                tokens_per_second=1.0,
            ),
        ]
        config = SimpleNamespace(
            resolved_model="test",
            max_iterations=2,
            num_ctx=8192,
            skills_payload={"skills": []},
        )
        tool_defs = [{
            "type": "function",
            "function": {
                "name": "probe_tool",
                "description": "Test tool",
                "parameters": {"type": "object", "properties": {}},
            },
        }]
        messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "Return JSON."},
        ]
        context_map = [
            {"round": 0, "role": "sys", "label": "system", "chars": 6, "auto_key": None, "msg_idx": 0},
            {"round": 0, "role": "user", "label": "prompt", "chars": 12, "auto_key": None, "msg_idx": 1},
        ]
        with patch.object(
            loop,
            "execute_tool_call",
            return_value=ToolCallResult(
                tool="probe_tool",
                function="probe_tool",
                module="test",
                arguments={},
                result={"ok": True},
            ),
        ):
            result = loop.run_tool_loop(
                config=config,
                messages=messages,
                tool_defs=tool_defs,
                catalog_gates={},
                active_tool_names={"probe_tool"},
                context_map=context_map,
                user_prompt="Return JSON.",
                logger=Mock(),
                quiet=True,
                call_llm_chat=Mock(side_effect=responses),
                stop_requested=lambda: False,
                clear_stop=lambda: None,
            )

        self.assertTrue(result[3])
        self.assertIn("model did not produce a synthesized answer", result[0])
        self.assertIn("probe_tool", result[0])

    def test_blocked_step_is_saved_as_review_required(self):
        key = self.create()
        self.store.execute(key, lambda task: Step(
            status="blocked",
            summary="The agent returned no checkpoint; inspect outputs before continuing.",
            next_action="Review the latest log and output files.",
        ))

        task = self.store.detail(key)
        self.assertEqual(task["status"], "blocked")
        self.assertIn("inspect outputs", task["summary"])
        self.assertEqual(task["events"][0]["event"], "Review required")

    def test_completion_with_unmet_criteria_continues_instead_of_completing(self):
        key = self.create()
        self.store.execute(key, lambda task: Step(
            status="completed",
            summary="Only 8 of 10 stories were found; additional research is needed.",
            unmet_criteria=["Find two more unique stories", "Write approximately 300 words per story"],
        ))

        task = self.store.detail(key)
        self.assertEqual(task["status"], "sleeping")
        self.assertFalse(task["criteria_met"])
        self.assertEqual(len(task["unmet_criteria"]), 2)
        self.assertIn("Address the unmet success criteria", task["next_action"])
        self.assertIn("Completion rejected", task["activity"])

        self.now += task["interval"]
        self.store.execute(key, lambda current: Step(
            status="completed",
            summary="Ten unique stories with original summaries are ready.",
            criteria_met=True,
            reviewer_verdict="accepted",
            completion_evidence="Verified ten entries and measured each summary against the requested length.",
        ))
        self.assertEqual(self.store.detail(key)["status"], "completed")

    def test_completion_without_attestation_or_next_action_is_blocked(self):
        key = self.create()
        self.store.execute(key, lambda task: Step(
            status="completed",
            summary="Only 8 unique stories found; additional research is needed to reach the target of 10.",
        ))

        task = self.store.detail(key)
        self.assertEqual(task["status"], "blocked")
        self.assertIsNone(task["criteria_met"])
        self.assertIn("completion evidence was missing", task["activity"])

    def test_interrupted_legacy_agent_requires_review(self):
        key = self.legacy_agent()
        with self.assertRaises(SystemExit):
            self.store.execute(key, Mock(side_effect=SystemExit))
        self.restart()
        self.assertEqual(self.store.detail(key)["status"], "blocked")

    def test_pause_during_step_keeps_checkpoint(self):
        key = self.create()

        def pause(task):
            self.assertEqual(self.store.control(key, "pause")["status"], "pausing")
            return Step(status="continue", summary="A complete", next_action="B")

        self.store.execute(key, pause)
        self.restart()
        task = self.store.detail(key)
        self.assertEqual((task["status"], task["summary"]), ("paused", "A complete"))

    def test_missing_action_blocks_and_deadline_stops(self):
        key = self.create(deadline=self.now + 60)
        self.store.execute(key, lambda task: Step(status="continue", summary="Done", next_action=None))
        self.assertEqual(self.store.detail(key)["status"], "blocked")
        self.now += 61
        self.store.control(key, "resume")
        self.store.execute(key, None)
        self.assertEqual(self.store.detail(key)["status"], "failed")

    def test_limits_and_stall(self):
        key  = self.create()
        for index in range(3):
            step = Step(status="continue", summary=f"Rephrased {index}", next_action=f"Repeat {index}")
            self.store.execute(key, lambda task: step)
            self.now += 30
        self.assertEqual(self.store.detail(key)["status"], "blocked")
        key = self.create(max_cycles=1)
        self.store.execute(key, lambda task: step)
        self.assertEqual(self.store.detail(key)["status"], "failed")
        key = self.create()
        for _ in range(4):
            self.store.execute(key, Mock(side_effect=Unavailable("Offline")))
            self.now += 300
        self.assertEqual(self.store.detail(key)["status"], "failed")

    def test_pause_and_sleep_excluded_and_extension_preserves_progress(self):
        key = self.create(minutes=1, interval=120)

        def work(task):
            self.now += 30
            return Step(status="continue", summary="Investigated", next_action="Check result", prompt_tokens=50)

        self.store.execute(key, work)
        self.store.control(key, "pause")
        self.now += 86400
        self.restart()
        self.store.control(key, "resume")
        self.now += 120
        self.store.execute(key, work)
        task = self.store.detail(key)
        self.assertEqual((task["status"], task["active_seconds"]), ("failed", 60))
        url = "/api/tasks/" + key
        self.assertEqual(self.client.post(url + "/extend", json={"minutes": -1}).status_code, 422)
        extended = self.client.post(url + "/extend", json={"minutes": 3}).json()
        self.assertEqual((extended["minutes"], extended["tokens_used"], extended["cycles"]), (4, 100, 2))
        self.assertEqual(extended["initial_state"]["minutes"], 1)
        self.store.control(key, "resume")
        self.store.execute(key, lambda t: Step(status="blocked", summary="Need input", next_action="Which format?"))
        self.assertEqual(self.store.detail(key)["next_action"], "Which format?")

    def test_steering_during_final_step_requires_recheck(self):
        key = self.create()

        def work(task):
            response = self.client.post(f"/api/tasks/{key}/steer", json={"note": "Include a table"})
            self.assertEqual(response.status_code, 200)
            return Step(status="completed", summary="Draft", criteria_met=True,
                        completion_evidence="Draft verified", reviewer_verdict="accepted")

        self.store.execute(key, work)
        self.restart()
        task = self.store.detail(key)
        self.assertEqual((task["status"], task["note"], task["criteria_met"]), ("sleeping", "Include a table", False))
        self.store.execute(key, lambda t: Step(status="blocked", summary=t["note"], next_action="Which columns?"))
        self.assertEqual(self.store.detail(key)["summary"], "Include a table")

    def test_monitor_waits_for_file_change_without_model_or_cycle_use(self):
        key = self.create(mode="monitor", watch_path="changes.txt")
        worker = Mock(return_value=Step(status="continue", summary="Checking", next_action="Wait"))
        self.store.execute(key, worker)
        self.restart()
        for _ in range(5):
            self.now += 10
            self.store.execute(key, worker)
        self.assertEqual((worker.call_count, self.store.detail(key)["cycles"]), (1, 1))
        (self.root / "changes.txt").write_text("new")
        self.now += 10
        self.store.execute(key, worker)
        self.assertEqual(worker.call_count, 2)
        self.assertNotIn("absent", worker.call_args.args[0]["observation"])

    def test_inactive_feed_waits_and_failed_observation_is_retried(self):
        key = self.create(mode="monitor", watch_feed=True)
        worker = Mock(return_value=Step(status="continue", summary="Checking", next_action="Wait"))
        entry = dict(domain="News", incoming_id="new", headline="Announcement")
        with patch("task_sources._get", side_effect=[[], [], OSError("Unavailable"), [entry]]):
            for _ in range(4):
                self.store.execute(key, worker)
                self.now += 30
        self.assertEqual(worker.call_count, 1)
        self.assertIn("Announcement", self.store.detail(key)["observation"])

    def test_network_snapshot_is_read_only_and_excludes_raw_outputs(self):
        run = {"network_id": "network_news", "ok": True, "elapsed_seconds": 5,
               "nodes": {"story": {"status": "completed", "outputs": {"text": "full article"}}}}
        with patch("task_sources._get", return_value={"run": run}) as get:
            key = self.create(network_id="network_news")
            get.assert_called_once_with("koreagentnetwork", "/api/networks/network_news/state")
        snapshot = self.store.detail(key)["network_result"]
        self.assertEqual(snapshot["nodes"]["story"]["status"], "completed")
        self.assertNotIn("full article", json.dumps(snapshot))

    def test_digest_survives_interruption_and_invalid_checkpoint_without_rewriting(self):
        articles = [
            f'<article><h2>Story {i}</h2><p>{"word " * 300}</p>'
            f'<a href="https://example.test/{i}">Source</a></article>'
            for i in range(10)
        ]
        self.replay_digest(articles, "Exactly 10 articles. Each article has exactly 300 words and a unique source link.")

    def test_process_100_records_skipping_successful_items_after_partial_failure(self):
        key = self.create(mode="batch")
        records = [f"record-{n}" for n in range(100)]
        sessions = Mock()
        config = SimpleNamespace(max_iterations=25, resolved_model="test", num_ctx=8192)
        saved = {}
        processed = []

        def process(user_prompt, **kwargs):
            response = dict(status="continue", completed="Saved records", next="Process pending records")
            if not saved:
                response["batch_items"] = records
            else:
                pending = json.JSONDecoder().raw_decode(user_prompt.split("pending IDs: ", 1)[1])[0]
                if not processed:
                    pending.remove("record-3")
                for name in pending:
                    saved[name] = "classified"
                    processed.append(name)
                response["batch_results"] = {name: name for name in pending}
            return json.dumps(response), 1, 1, True, 1

        def run(task):
            return agent_step(task, sessions, config, {"status": "ready"}, process, nullcontext)

        with patch("task_execution.get_working_data_values", return_value=saved):
            self.store.execute(key, run)
            saved["source"] = "input"
            for n in range(11):
                if n == 5:
                    self.restart()
                self.now += 5
                self.store.execute(key, run)
        self.assertCountEqual(processed, records)
        self.assertEqual(set(self.store.detail(key)["batch_results"]), set(records))

    def replay_digest(self, articles, criteria):
        from skill_executor import execute_tool_call, skill_manager

        self.enterContext(patch("KoreCommon.datauser_fs.get_datauser_root", return_value=self.root))
        self.enterContext(patch("sessions.tool_state.fetch_conversation_for_session", return_value=None))
        self.enterContext(patch.object(skill_manager, "get_tool", return_value=None))
        request = TaskRequest(objective="Prepare a local HTML digest", mode="batch", criteria=criteria)
        key = self.store.create(request)["id"]
        folder = f"PersistentTasks/{key}/run-1"
        ids = [f"story-{index}" for index in range(len(articles))]
        paths = [f"{folder}/item_{index:06d}.html" for index in range(1, len(articles) + 1)]
        sessions = Mock()
        config = SimpleNamespace(max_iterations=25, resolved_model="test", num_ctx=8192)
        reviewer = Mock(return_value=SimpleNamespace(
            response='{"verdict":"accept","findings":[]}', tool_calls=[], prompt_tokens=3, completion_tokens=2,
        ))

        def write(path, content):
            result = execute_tool_call("file_write", {"path": "datauser/" + path, "content": content}, {},
                                       catalog_gates={"file_write": (
                                           "KoreAgent/app/system_skills/FileAccess/file_access_skill.py", "file_write"
                                       )})
            self.assertFalse(result.is_error, result.result)

        def model(user_prompt, **kwargs):
            if "Return batch_items" in user_prompt:
                reply = dict(status="continue", completed="Selected", next="Process", batch_items=ids)
            elif "pending IDs:" in user_prompt:
                pending = json.JSONDecoder().raw_decode(user_prompt.split("pending IDs: ", 1)[1])[0]
                for name in pending:
                    index = ids.index(name)
                    write(paths[index], articles[index])
                    if index == 3:
                        raise SystemExit("simulated restart")
                return "{broken", 10, 5, True, 1
            else:
                body = "".join((self.root / path).read_text(encoding="utf8") for path in paths)
                write("digest.html", "<html><body>" + body + "</body></html>")
                reply = dict(status="completed", completed="Assembled", evidence="Checked saved articles",
                             output="digest.html")
            return json.dumps(reply), 10, 5, True, 1

        def run(task):
            return agent_step(task, sessions, config, {"status": "ready"}, model, nullcontext, reviewer)

        self.store.execute(key, run)
        self.now += 5
        with self.assertRaises(SystemExit):
            self.store.execute(key, run)
        self.restart()
        url = f"/api/tasks/{key}/output"
        self.assertEqual(self.client.get(url, params={"path": paths[0]}).text.strip(), articles[0])
        self.assertEqual(self.client.get(url, params={"path": "persistent_tasks.sqlite3"}).status_code, 404)
        self.store.execute(key, run)
        self.assertEqual(self.store.detail(key)["batch_results"], dict(zip(ids, paths)))
        reviewer.assert_not_called()
        self.now += 5
        self.store.execute(key, run)
        task = self.store.detail(key)
        self.assertEqual(task["status"], "completed", task["activity"])
        self.assertEqual(len(task["operations"]), len(articles) + 1)
        preview = self.client.get(url, params={"path": "digest.html"})
        self.assertIn("text/plain", preview.headers["content-type"])
        self.assertEqual(preview.text.count("<article>"), len(articles))
        reviewer.assert_called_once()
        return preview.text

