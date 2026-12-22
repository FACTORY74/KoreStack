"""Exercise the adaptive worker with no model, service or delivery calls."""
import json
import os
import sys
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(os.environ["KORESTACK_ROOT"])
sys.path.insert(0, str(ROOT / "KoreAgent" / "app"))

from task_execution import agent_step  # noqa: E402


def response(text):
    return SimpleNamespace(response=text, tool_calls=[], prompt_tokens=3, completion_tokens=2)


class TaskWorker(unittest.TestCase):
    def setUp(self):
        self.task = dict(id="example", mode="auto", objective="Summarise results", criteria="Cite sources",
                         note="Use approved sources", operations=[], outputs=[])
        self.sessions = Mock()
        self.sessions.kc_ensure_conversation.return_value = {
            "id": 7, "tools_active": ["read"], "background_context": "old", "messages": ["old"]
        }
        self.config = SimpleNamespace(max_iterations=50, resolved_model="test", num_ctx=65536)
        self.model = Mock()
        self.reviewer = Mock(return_value=response('{"verdict":"accept"}'))

    def turn(self, reply, *, review=True):
        text = reply if isinstance(reply, str) else json.dumps(reply)
        self.model.return_value = (text, 10, 6, True, 1)
        return agent_step(self.task, self.sessions, self.config, {"status": "ready"}, self.model,
                          nullcontext, self.reviewer if review else None)

    def test_first_useful_action_without_conversation_history(self):
        self.task.update(plan_history=["old plan"] * 100, attempts=["old attempt"] * 100,
                         operations=[dict(tool="read", reference=str(i), summary="x" * 5000) for i in range(100)],
                         observation="New feed item", outputs=["draft.md"])
        for mode in ("auto", "direct", "research", "investigate", "monitor", "optimise"):
            with self.subTest(mode=mode):
                self.task["mode"] = mode
                step = self.turn(dict(status="continue", completed="Saved draft", next="Verify", output="draft.md",
                                      retryable=True, reviewer_verdict="accepted"))
                self.assertEqual((step.summary, step.output, step.next_action), ("Saved draft", "draft.md", "Verify"))
                self.assertFalse(step.retryable)
                self.assertIsNone(step.reviewer_verdict)
                kwargs = self.model.call_args.kwargs
                self.assertEqual(kwargs["bound_session_id"], "task_example")
                self.assertIsNone(kwargs["session_context"])
                self.assertEqual(kwargs["conversation_entry"], {"id": 7, "tools_active": ["read"]})
                prompt = kwargs["user_prompt"]
                self.assertLess(len(prompt), 4000)
                self.assertNotIn("old", prompt)
                self.assertIn("Use approved sources", prompt)
                self.assertIn('"reference": "99"', prompt)
                self.assertEqual("New feed item" in prompt, mode == "monitor")
        _, request, reply = self.sessions.kc_save_turn.call_args.args
        self.assertIn("Summarise results", request)
        self.assertIn("Saved draft", reply)
        self.assertNotIn("operations", request)
        self.reviewer.assert_not_called()

    def test_blocked_needs_a_question_and_no_claim(self):
        self.task["mode"] = "batch"
        blocked = dict(status="blocked", completed="No source", next="Which file should I read?")
        self.assertEqual(self.turn(blocked).status, "blocked")
        for change in (dict(next=" "), dict(criteria_met=True), dict(evidence="claimed")):
            self.assertTrue(self.turn({**blocked, **change}, review=False).retryable)

    @patch("task_execution.get_working_data_values", return_value={"ref-a": "saved item", "ref-empty": " "})
    def test_batch_skips_processed_ids_and_rejects_early_completion(self, values):
        self.task["mode"] = "batch"
        checkpoint = dict(status="continue", completed="Queued", next="Process")
        self.assertTrue(self.turn(dict(**checkpoint, batch_items=["a", "a"]), review=False).retryable)
        self.task["batch_items"] = self.turn(dict(**checkpoint, batch_items=["a", "b"])).batch_items
        for missing in ("ref-empty", "invented"):
            self.assertTrue(self.turn(dict(**checkpoint, batch_results={"a": missing}), review=False).retryable)
        self.task["batch_results"] = self.turn(dict(**checkpoint, batch_results={"a": "ref-a"})).batch_results
        values.assert_called_with("task_example")
        self.assertTrue(self.turn(dict(**checkpoint, batch_results={"a": "again"}), review=False).retryable)
        self.assertIn('pending IDs: ["b"]', self.model.call_args.kwargs["user_prompt"])
        done = dict(status="completed", completed="Compiled", evidence="Both rows")
        self.assertTrue(self.turn(done, review=False).retryable)
        self.task["outputs"] = ["item-b.md"]
        self.task["batch_results"].update(self.turn(dict(**checkpoint, batch_results={"b": "item-b.md"})).batch_results)
        with patch("task_execution._inspect_files", return_value=[{"path": "item-b.md"}]):
            self.assertEqual(self.turn(done).reviewer_verdict, "accepted")

    def test_checkpoint_repair_does_not_repeat_work_or_claim_completion(self):
        self.reviewer.return_value = response('{"status":"continue","completed":"Written","next":"Inspect"}')
        step = self.turn("invalid")
        self.assertEqual((step.summary, step.prompt_tokens, step.completion_tokens), ("Written", 13, 8))
        self.assertIsNone(self.reviewer.call_args.kwargs["tools"])
        self.model.assert_called_once()
        self.reviewer.return_value = response('{"status":"completed","completed":"Written","evidence":"I checked"}')
        self.assertTrue(self.turn("invalid").retryable)
        self.assertEqual(self.reviewer.call_count, 2)

    @patch("task_execution._inspect_files")
    def test_repair_only_failed_checks_then_review_saved_evidence(self, inspect):
        self.task["network_result"] = {"run": "r1"}
        claim = dict(status="completed", completed="Written", output="report.md", evidence="Two citations")
        inspect.side_effect = ValueError("Missing citation in section 2")
        step = self.turn(claim)
        self.assertEqual(step.status, "continue")
        self.assertIn("section 2", step.next_action)
        self.reviewer.assert_not_called()
        inspect.side_effect = None
        inspect.return_value = [{"path": "report.md", "source_urls": 2}]
        self.reviewer.return_value = response('{"verdict":"revise","findings":["Check attribution"]}')
        step = self.turn(claim)
        self.assertEqual((step.status, step.reviewer_verdict), ("continue", "rejected"))
        self.assertIn("Check attribution", step.next_action)
        self.assertIn("continue:", self.sessions.kc_save_turn.call_args.args[2])
        self.assertIn("Check attribution", self.sessions.kc_save_turn.call_args.args[2])
        review = self.reviewer.call_args.kwargs
        self.assertIsNone(review["tools"])
        self.assertLessEqual(review["num_ctx"], 8192)
        payload = json.loads(review["messages"][1]["content"])
        self.assertEqual(payload["measured_files"], inspect.return_value)
        self.assertEqual(payload["network_result"], {"run": "r1"})
        self.assertNotIn("plan", payload)

    def test_saved_legacy_task_keeps_its_existing_protocol(self):
        del self.task["mode"]
        step = self.turn(dict(status="continue", summary="Saved draft", next_action="Check"), review=False)
        self.assertTrue(step.retryable)
        self.assertIn("durable plan", step.summary)
        self.assertIn("planning-only", self.model.call_args.kwargs["user_prompt"])
        self.sessions.create_session_context.assert_called_once_with(session_id="task_example")
