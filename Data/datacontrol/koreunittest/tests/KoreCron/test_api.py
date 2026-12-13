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
