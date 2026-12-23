"""Offline workspace integration tests with a bounded scripted local model."""
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(os.environ["KORESTACK_ROOT"])
sys.path.insert(0, str(ROOT / "KoreAgent" / "app"))

from api.routes_tasks import register_task_routes
from persistent_tasks import TaskRequest, TaskStore
import workspace_worker as worker


def answer(**fields):
    return dict(response=json.dumps(fields), prompt_tokens=12, completion_tokens=6, call_id=42)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = 1000
        self.store = TaskStore(self.root, self.root, lambda: self.now)
        self.store.start()
        app = FastAPI()
        register_task_routes(app, self.store, self.root)
        self.client = TestClient(app)

    def create(self, count=0, **kwargs):
        if count:
            (self.root / "items.json").write_text(json.dumps([f"source {i}" for i in range(count)]))
            kwargs["source_path"] = "items.json"
        task = self.store.create(TaskRequest(mode="workspace", objective="Organise records",
                                             criteria="Identify useful findings", **kwargs))
        self.key = task["id"]
        self.url = "/api/tasks/" + self.key

    def model(self, task, row, messages, limit):
        if row.get("batch"):
            return answer(**{str(item["id"]): item["body"] for item in row["batch"]})
        if row["draft"]:
            return answer(accepted=True)
        if row["kind"] == "extract":
            return answer(result="found " + row["body"], quote=row["body"])
        return answer(result="synthesis")

    def step(self, model=None):
        self.now += 20
        self.store.execute(self.key, model or self.model)
        return self.store.detail(self.key)

    def complete(self):
        for _ in range(30):
            task = self.step()
            if task["status"] == "completed":
                return task
        self.fail(task["activity"])

    def test_snapshot_join_search_reopen_branch(self):
        self.create(6)
        (self.root / "items.json").unlink()
        self.step()
        self.store.start()
        task = self.complete()
        self.assertEqual(task["workspace"]["counts"], {"accepted": 9})
        self.assertEqual(task["tokens_used"], task["cycles"] * 18)
        self.assertEqual(self.store.preview(self.key, task["outputs"][0]), "synthesis")
        index = json.loads(self.store.preview(self.key, task["outputs"][1]))
        self.assertEqual(len(index), 9)
        records = self.client.get(self.url + "/workspace", params={"query": "source 3"}).json()["items"]
        self.assertEqual(len(records), 1)
        self.assertEqual(self.client.post(self.url + f"/workspace/{records[0]['id']}/retry").status_code, 200)
        self.assertEqual(self.store.detail(self.key)["workspace"]["counts"]["accepted"], 6)
        self.store.control(self.key, "resume")
        updated = self.complete()
        self.assertEqual(updated["cycles"], task["cycles"] + 4)
        self.store.delete(self.key)
        with self.store.connect() as db:
            for table in ("work_items", "work_results", "work_edges", "work_attempts", "work_search", "work_editions"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_split_and_review(self):
        self.create()
        task = self.step(lambda *args: answer(questions=["Compare costs", "Compare results"]))
        self.assertEqual(task["workspace"]["counts"], {"waiting": 2, "ready": 2})
        self.step()
        self.step()
        self.step()
        task = self.step()
        self.assertEqual(task["workspace"]["items"][1]["draft"], "synthesis")
        self.store.start()
        task = self.step(lambda *args: answer(accepted=False, reason="Missing example"))
        self.assertIn("Missing example", task["activity"])
        self.assertEqual(self.complete()["workspace"]["counts"]["accepted"], 4)

    def test_deferred_does_not_spend_budget_or_use_chat_queue(self):
        self.create()
        queue = Mock()
        queue.get_state.return_value = {"queue_count": 0}
        self.store.dispatch(queue, None, None)
        queue.enqueue.assert_not_called()
        task = self.step(Mock(side_effect=worker.Deferred("busy")))
        self.assertEqual((task["cycles"], task["active_seconds"], task["tokens_used"]), (0, 0, 0))
        self.assertEqual(task["status"], "sleeping")

    def test_blocked_sibling_and_partial(self):
        self.create(2)
        for _ in range(3):
            self.step(lambda *args: answer(result="bad", quote="made up"))
        self.step()
        task = self.step()
        self.assertEqual(task["status"], "blocked")
        self.assertEqual(task["workspace"]["counts"]["accepted"], 1)
        self.assertIn("partial", task["outputs"][0])
        self.store.control(self.key, "resume")
        self.complete()

    def test_interrupted_claim_and_limit(self):
        self.create(3, max_cycles=1)
        with self.store.connect(True) as db:
            worker.claim(self.store, db, self.store.load(db, self.key))
        self.store.start()
        self.step()
        task = self.step()
        self.assertTrue(task["limit_reached"])
        self.assertEqual(task["workspace"]["counts"]["accepted"], 1)
        self.store.control(self.key, "extend", extension={"max_cycles": 10})
        self.store.control(self.key, "resume")
        self.complete()

    def test_cancel_and_steer_while_in_flight(self):
        self.create()
        def redirect(*args):
            self.store.control(self.key, "steer", "New focus")
            return answer(result="stale")
        self.assertNotIn("accepted", self.step(redirect)["workspace"]["counts"])
        def cancel(*args):
            self.store.control(self.key, "cancel")
            return answer(result="ignore")
        task = self.step(cancel)
        self.assertEqual(task["status"], "cancelled")
        self.assertNotIn("accepted", task["workspace"]["counts"])

    def test_bounded_prompt_and_isolated_inputs(self):
        self.create(1000)
        model = Mock(return_value=answer(result="ok", quote="source 0"))
        task = self.step(model)
        self.assertLess(len(str(model.call_args.args[2])), 1800)
        self.assertTrue(task["workspace"]["more"])
        with self.assertRaises(ValueError):
            self.create(source_path="../outside")

    def test_recover_saved_reply_before_validation(self):
        self.create()
        with self.store.connect(True) as db:
            task = self.store.load(db, self.key)
            work, _ = worker.claim(self.store, db, task)
        worker.stage(self.store, task, work, answer(result="durable"))
        self.store.start()
        task = self.step(Mock(side_effect=AssertionError("repeated inference")))
        self.assertEqual(task["tokens_used"], 18)
        self.assertEqual(task["workspace"]["items"][0]["content"], "durable")

    def test_source_revision_and_review_repair(self):
        self.create(2)
        task = self.complete()
        (self.root / "items.json").write_text('["changed entry","source 1"]')
        self.assertEqual(self.client.post(self.url + "/refresh-sources", json={}).status_code, 200)
        self.store.control(self.key, "resume")
        self.step()
        self.step()
        item = task["workspace"]["items"][0]["id"]
        retry = self.step(lambda *args: answer(accepted=False, repair_input=item, reason="Check input"))
        self.assertEqual(retry["workspace"]["counts"]["accepted"], 1)
        updated = self.complete()["workspace"]["items"]
        self.assertEqual([item["version"] for item in updated], [3, 1, 2])

    def test_batch_retries_only_missing_passages(self):
        self.create(5)
        for _ in range(3):
            self.step()
        def partial(task, row, *args):
            self.assertEqual(len(row["batch"]), 2)
            return answer(**{str(row["id"]): row["body"]})
        result = self.step(partial)
        self.assertEqual(result["batch_size"], 1)
        self.assertEqual(result["workspace"]["counts"]["accepted"], 4)
        self.assertEqual(self.step()["workspace"]["counts"]["accepted"], 5)

    def test_reject_prompt_echo(self):
        self.create()
        self.step()
        task = self.step(lambda *args: answer(result="complete final document in requested format"))
        self.assertFalse(task["outputs"])
        self.assertIn("Missing nonempty", task["activity"])

    def test_oversize_switches_to_planning_and_resets_join_attempts(self):
        self.create()
        self.step(lambda *args: answer(result="x" * 1601))
        self.store.start()
        plan = Mock(return_value=answer(questions=["Check retrieval", "Check grouping"]))
        task = self.step(plan)
        self.assertIn("Planning only", plan.call_args.args[2][0]["content"])
        parent = task["workspace"]["items"][0]
        self.assertEqual((parent["kind"], parent["failures"], parent["draft"]), ("join", 0, ""))
        self.step()
        self.step()
        self.step(lambda *args: answer(result="large " * 300))
        condense = Mock(return_value=answer(result="Concise finding"))
        self.step(condense)
        self.assertIn("draft_to_condense", condense.call_args.args[2][1]["content"])
        self.complete()

    def test_resume_preexisting_length_block(self):
        self.create()
        with self.store.connect(True) as db:
            db.execute("UPDATE work_items SET failures=3,state='blocked',problem=? WHERE kind='solve'",
                       ("Shorten the result to 1600 characters.",))
        self.assertIn("1600", self.step()["next_action"])
        self.store.control(self.key, "resume")
        plan = Mock(return_value=answer(questions=["Compare causes", "Verify causes"]))
        self.step(plan)
        self.assertIn("Planning only", plan.call_args.args[2][0]["content"])
        self.complete()

    def test_oversize_child_condenses_without_more_expansion(self):
        self.create()
        self.step(lambda *args: answer(questions=["Check retrieval", "Check grouping"]))
        self.step(lambda *args: answer(result="x" * 1700))
        compact = Mock(return_value=answer(result="Scoped result"))
        task = self.step(compact)
        self.assertIn("draft_to_condense", compact.call_args.args[2][1]["content"])
        self.assertEqual(len(task["workspace"]["items"]), 4)
        self.complete()

    def test_plan_over_budget_condenses_saved_answer(self):
        self.create(max_cycles=5)
        self.step(lambda *args: answer(result="saved " * 300))
        self.step(lambda *args: answer(questions=["Check costs", "Check impact"]))
        condense = Mock(return_value=answer(result="Short answer"))
        self.step(condense)
        self.assertIn("saved ", condense.call_args.args[2][1]["content"])
        self.complete()

    def test_search_crosses_groups_and_pins_dependency(self):
        self.create(5)
        for _ in range(4):
            self.step()
        task = self.step(lambda *args: answer(search="source 4"))
        self.assertIn("Found 1 additional", task["activity"])
        combined = self.step()["workspace"]["items"][5]
        self.assertEqual(len(json.loads(combined["inputs"])), 5)
        self.complete()

    def test_judgement_children_receive_original_evidence(self):
        self.create(5)
        for _ in range(4):
            self.step()
        self.step(lambda *args: answer(questions=["Find constraints", "Identify counterexamples"]))
        model = Mock(return_value=answer(result="judgement"))
        self.step(model)
        context = json.loads(model.call_args.args[2][1]["content"])
        self.assertEqual(len(context["inputs"]), 4)
        self.complete()
