import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from KoreCron import main as cron


class KoreCronApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        for name, path in (
            ("STORE_FILE", root / "triggers.json"),
            ("STATE_FILE", root / "state.json"),
            ("RUN_HISTORY_FILE", root / "history.json"),
        ):
            patcher = patch.object(cron, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)

        networks_patcher = patch.object(cron, "_networks", return_value=[])
        networks_patcher.start()
        self.addCleanup(networks_patcher.stop)
        cron.RUN_STATUSES.clear()
        self.addCleanup(cron.RUN_STATUSES.clear)
        self.client = TestClient(cron.app)

    def test_create_list_and_reject_duplicate_trigger(self) -> None:
        created = self.client.post(
            "/api/triggers",
            json={"name": "Daily Unit Tests", "schedule": "30", "target": "unit_test"},
        )

        self.assertEqual(created.status_code, 200)
        trigger = created.json()
        self.assertEqual(trigger["schedule"], {"type": "interval", "minutes": 30})

        listed = self.client.get("/api/triggers")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["triggers"][0]["id"], trigger["id"])
        self.assertEqual(listed.json()["triggers"][0]["target_text"], "Unit tests")

        duplicate = self.client.post(
            "/api/triggers",
            json={"name": "daily unit tests", "schedule": "30", "target": "unit_test"},
        )
        self.assertEqual(duplicate.status_code, 409)

    def test_invalid_schedule_and_trigger_run_conflict_are_reported(self) -> None:
        invalid = self.client.post(
            "/api/triggers",
            json={"name": "Invalid", "schedule": "25:61", "target": "unit_test"},
        )
        self.assertEqual(invalid.status_code, 400)

        created = self.client.post(
            "/api/triggers",
            json={"name": "Run Me", "schedule": "10", "target": "unit_test"},
        )
        trigger_id = created.json()["id"]
        with patch.object(cron, "_dispatch", return_value=True):
            queued = self.client.post(f"/api/triggers/{trigger_id}/run")
        self.assertEqual(queued.status_code, 200)
        self.assertEqual(queued.json(), {"queued": True, "name": "Run Me"})

        with patch.object(cron, "_dispatch", return_value=False):
            conflict = self.client.post(f"/api/triggers/{trigger_id}/run")
        self.assertEqual(conflict.status_code, 409)

    def test_manual_start_updates_last_run_without_moving_schedule(self) -> None:
        trigger = self.client.post("/api/triggers", json={
            "name": "Run Me", "schedule": "30", "target": "unit_test",
        }).json()
        key = trigger["id"]
        cron._write(cron.STATE_FILE, {key: "2025-01-01T08:30:00"})
        with patch.object(cron.threading, "Thread") as worker:
            self.assertTrue(cron.run_trigger(key)["queued"])
            worker.return_value.start.assert_called_once()
        running = self.client.get("/api/triggers").json()["triggers"][0]
        self.assertEqual(running["last_run"], running["run_status"]["started_at"])
        self.assertEqual(running["next_fire"], "2025-01-01T09:00:00")

        with patch.object(cron, "_fire", side_effect=RuntimeError("fixture failure")):
            cron._run(trigger)
        cron.RUN_STATUSES.clear()
        restored = self.client.get("/api/triggers").json()["triggers"][0]
        self.assertEqual(restored["last_run"], restored["last_outcome"]["attempted_at"])
        self.assertFalse(restored["last_outcome"]["succeeded"])
        self.assertEqual(restored["next_fire"], running["next_fire"])

    def test_test_jobs_wait_for_results_and_persist_build_outcome(self):
        for target, passed, failed, pending in (
            ("unit_test", 2, 0, 0), ("system_test", 1, 1, 0), ("system_test", 1, 0, 1)
        ):
            with self.subTest(target=target, failed=failed, pending=pending):
                trigger = {"id": target, "target": target, "name": target}
                started = {"started": True, "build_id": "build1"}
                active = {"ok": True, "build_id": "build1", "active": True}
                done = dict(active, active=False, total=2, passed=passed, failed=failed, pending=pending)
                with patch.object(cron, "_http", side_effect=[started, active, done]) as http, patch.object(
                    cron.STOP, "wait", return_value=False
                ):
                    self.assertTrue(cron._start_status(trigger))
                    cron._run(trigger)
                base = cron._service_url("koreunittest" if target == "unit_test" else "koretest2")
                self.assertEqual(http.call_args_list[0].args, ("POST", base + "/api/sessions"))
                self.assertEqual(http.call_args_list[-1].args, ("GET", base + "/status"))
                outcome = cron._read(cron.RUN_HISTORY_FILE, {})[target][-1]
                self.assertEqual(outcome["succeeded"], passed == 2)
                self.assertIn(f"{passed}/2 passed, {failed} failed, {pending} pending", outcome["detail"])

    def test_build_change_cannot_report_success(self):
        with patch.object(cron, "_http", side_effect=[
            {"started": True, "build_id": "original"},
            {"ok": True, "active": False, "build_id": "new", "passed": 1, "total": 1, "failed": 0, "pending": 0},
        ]):
            with self.assertRaisesRegex(RuntimeError, "original"):
                cron._fire({"target": "unit_test"})

    def test_delete_removes_trigger_schedule_state(self) -> None:
        created = self.client.post(
            "/api/triggers",
            json={"name": "Remove Me", "schedule": "08:30", "target": "system_test"},
        )
        trigger_id = created.json()["id"]
        cron._write(cron.STATE_FILE, {trigger_id: "2025-01-01T08:30:00"})

        deleted = self.client.delete(f"/api/triggers/{trigger_id}")

        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(cron._triggers(), [])
        self.assertNotIn(trigger_id, json.loads(cron.STATE_FILE.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
