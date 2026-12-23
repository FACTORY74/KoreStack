"""End-to-end reasoning graph tests with no live model or external effects."""
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(os.environ["KORESTACK_ROOT"])
sys.path.insert(0, str(ROOT / "KoreAgent" / "app"))

from persistent_tasks import TaskRequest, TaskStore
import workspace_worker as worker


class InvestigationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = 1_000
        self.store = TaskStore(self.root, self.root, lambda: self.now)
        self.store.start()
        self.calls = []

    def create(self, source=False, **opts):
        if source:
            self.path = self.root / "records.json"
            self.path.write_text('["Cedar supplied power.", "Elm is pending."]')
            opts["source_path"] = self.path.name
        self.task = self.store.create(TaskRequest(
            mode="workspace", objective="Design an experiment. Consider Cedar and Elm separately.",
            criteria="Test each explanation. Label uncertainty.", **opts))
        self.key = self.task["id"]

    def model(self, task, row, messages, limit):
        kind = row["kind"]
        prompt = json.loads(messages[1]["content"])
        self.calls.append((kind, prompt))
        if kind == "outline":
            data = {"subject": "Verify power deliveries"}
        elif kind == "hypothesis":
            self.assertNotIn("objective", prompt)
            self.assertNotIn("checks", prompt)
            self.assertNotIn("Elm" if prompt["topic"] == "Cedar" else "Cedar", str(prompt))
            data = dict(hypothesis="The plant can deliver power.", assumption="Power meters work.")
        elif kind == "alignment":
            data = dict(example_input="Load attached", expected_output="Positive power delivery",
                        verdict="explains", reason="Delivery is possible.")
        elif kind == "requirement":
            data = dict(needed="A signed meter reading is needed.", terms=[prompt["topic"], "meter"])
        elif kind == "evaluate":
            m = prompt["retrieve"]["matches"][0]
            data = dict(source=m["id"], assessment="supports", quote=m["text"], interpretation="Possible delivery")
        elif kind == "test":
            data = dict(procedure="Compare metered power against an offline control.",
                        control="Hold load constant.", measure="Compare meter readings.",
                        prediction="The meter registers positive power.", falsifier="No positive power is measured.")
        elif kind == "challenge":
            data = dict(verdict="pass", reason="The control is specified.")
        elif row["draft"]:
            data = dict(checks=[True, True], section=0, step="comparison", reason="Meets the checks.")
        else:
            data = dict(order=[2, 1], comparison="Both tests are feasible.", rationale="Inspect Elm first.")
        return dict(response=json.dumps(data), prompt_tokens=100, completion_tokens=50)

    def step(self, model=None):
        self.now += 30
        self.store.execute(self.key, model or self.model)
        return self.store.detail(self.key)

    def complete(self, model=None):
        for _ in range(45):
            task = self.step(model)
            if task["status"] == "completed":
                return task
            self.assertEqual(task["status"], "sleeping", task["activity"])
        self.fail("Exceeded test step budget")

    def test_contract_stable_across_restart_and_unknown_requires_no_call(self):
        self.create()
        self.step()
        self.store.start()
        task = self.complete()
        self.assertEqual(task["contract"], self.task["contract"])
        self.assertEqual(task["contract"]["intent"], "proposal")
        self.assertEqual(task["workspace"]["metrics"]["unknown"], 2)
        self.assertEqual(task["cycles"], len(self.calls))
        self.assertFalse(any(k in ("retrieve", "evaluate") for k, _ in self.calls))
        self.assertIn("Elm → Cedar", self.store.preview(self.key, task["outputs"][0]))
        self.assertEqual(self.calls[-1][1]["checks"], task["contract"]["checks"])
        final_review = self.calls[-1][1]
        self.assertNotIn("candidate", final_review)
        self.assertIn("Elm → Cedar", final_review["comparison_and_order"])
        self.assertNotIn("procedure", final_review["sections"][0])
        self.assertIn("evidence_needed", final_review["sections"][0])
        self.assertTrue(all("procedure" in p["test"] for k, p in self.calls if k == "challenge"))

    def test_exact_quotes_and_changed_source_reopen_only_affected_path(self):
        self.create(source=True)
        task = self.complete()
        self.assertEqual(task["workspace"]["metrics"]["grounded"], 2)
        self.assertGreater(task["workspace"]["metrics"]["grounded_per_1000"], 0)
        self.path.write_text('["Cedar changed status.", "Elm is pending."]')
        self.store.refresh_sources(self.key)
        self.store.control(self.key, "resume")
        self.calls.clear()
        updated = self.complete()
        self.assertEqual([p["topic"] for k, p in self.calls if k == "evaluate"], ["Cedar"])
        self.assertIn("Cedar changed status.", self.store.preview(self.key, updated["outputs"][0]))

    def test_retrieval_and_inspector_are_limited_to_current_workspace(self):
        self.create(source=True)
        self.create(reasoning="investigation")
        task = self.complete()
        self.assertEqual(task["contract"]["intent"], "investigation")
        self.assertEqual(task["workspace"]["metrics"]["grounded"], 0)
        import task_workspace as ws
        with self.store.connect() as db:
            self.assertEqual(ws.inspect(db, task, kind="source")["items"], [])
            reviews = ws.inspect(db, task, kind="challenge")["items"]
            self.assertEqual(len(reviews), 2)
            self.assertTrue(all(r["kind"] == "challenge" for r in reviews))

    def test_repeated_disagreement_is_bounded(self):
        self.create()
        def disagree(*args):
            result = self.model(*args)
            if args[1]["kind"] == "alignment":
                result["response"] = json.dumps(dict(json.loads(result["response"]), verdict="unrelated"))
            return result
        for _ in range(25):
            task = self.step(disagree)
            if task["status"] == "blocked":
                break
        self.assertEqual(task["status"], "blocked")
        self.assertIn("disagreement", task["next_action"])
        self.assertEqual(task["workspace"]["metrics"]["revisions"], 4)
        self.store.control(self.key, "resume")
        self.complete()

    def test_bad_quote_cannot_become_grounded(self):
        self.create(source=True)
        def bad(*args):
            result = self.model(*args)
            if args[1]["kind"] == "evaluate":
                result["response"] = json.dumps(dict(json.loads(result["response"]), quote="fabricated"))
            return result
        for _ in range(30):
            task = self.step(bad)
            if task["status"] == "blocked":
                break
        self.assertEqual(task["status"], "blocked")
        self.assertEqual(task["workspace"]["metrics"]["grounded"], 0)

    def test_final_review_repairs_only_failed_requirement(self):
        self.create()
        rejected = False
        def review(*args):
            nonlocal rejected
            result = self.model(*args)
            if args[1]["draft"] and not rejected:
                rejected = True
                result["response"] = json.dumps(dict(checks=[False, True], section=1, step="requirement",
                                                     reason="Specify a meter type."))
            return result
        task = self.complete(review)
        self.assertEqual(task["workspace"]["metrics"]["revisions"], 1)
        self.assertGreater(task["workspace"]["metrics"]["resolved_per_1000"], 0)
        self.assertEqual([p["topic"] for k, p in self.calls if k == "requirement"], ["Cedar", "Elm", "Cedar"])
        self.assertEqual([p["topic"] for k, p in self.calls if k == "hypothesis"], ["Cedar", "Elm"])

    def test_challenge_can_request_local_repair(self):
        self.create()
        def reject_once(*args):
            result = self.model(*args)
            if args[1]["kind"] == "challenge" and sum(k == "challenge" for k, _ in self.calls) == 1:
                result["response"] = json.dumps(dict(verdict="test", reason="Define control."))
            return result
        self.complete(reject_once)
        self.assertEqual([p["topic"] for k, p in self.calls if k == "test"], ["Cedar", "Cedar", "Elm"])

    def test_opposite_outcome_repaired_before_retrieval(self):
        self.create()
        def reject_once(*args):
            result = self.model(*args)
            if args[1]["kind"] == "alignment" and sum(k == "alignment" for k, _ in self.calls) == 1:
                result["response"] = json.dumps(dict(json.loads(result["response"]), verdict="opposite"))
            return result
        task = self.complete(reject_once)
        self.assertEqual([k for k, _ in self.calls[:6]],
                         ["outline", "hypothesis", "alignment", "hypothesis", "alignment", "requirement"])
        self.assertEqual(task["workspace"]["metrics"]["resolved_reviews"], 1)

    def test_invalid_order_and_empty_fields(self):
        self.create()
        def broken(*args):
            result = self.model(*args)
            kind = args[1]["kind"]
            if kind == "requirement" and not args[1]["failures"]:
                result["response"] = json.dumps(dict(needed=",", terms=["meter", "test"]))
            if kind == "final" and not args[1]["failures"]:
                result["response"] = json.dumps(dict(order=[1, 1], comparison="Some comparison", rationale="reason"))
            return result
        self.assertEqual(self.complete(broken)["cycles"], 16)

    def test_standard_opt_out_and_legacy_child_scope(self):
        self.create(reasoning="standard")
        self.assertNotIn("contract", self.task)
        row = dict(purpose="Only this question", depth=1, problem="", kind="solve", draft="", failures=0)
        prompt = worker.brief(self.task, row, [])
        self.assertNotIn("Elm", str(prompt))
        self.assertNotIn("Label uncertainty", str(prompt))
