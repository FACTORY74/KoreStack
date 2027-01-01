# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Test coverage for database regressions.
# Exercises the expected behaviour and regression boundaries for this area.
# MARK: FUNCTIONS
# Primary types: DatabaseRegressionTests.
# Function inventory:
# - test_message_tags_include_direction_and_supplied_values: Implements the test message tags include direction and supplied values operation for this module.
# - test_conversation_get_preserves_malformed_scratchpad_payload: Implements the test conversation get preserves malformed scratchpad payload operation for this module.
# - test_conversation_get_preserves_malformed_datasets_payload: Implements the test conversation get preserves malformed datasets payload operation for this module.
# - test_conversation_clear_history_resets_model_context: Implements conversation history reset coverage.
# - test_init_db_migrates_legacy_datasets_out_of_scratchpad: Implements the test init db migrates legacy datasets out of scratchpad operation for this module.
# ====================================================================================================

import json
import sqlite3
import tempfile
import unittest
import os
from pathlib import Path
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(os.environ["KORESTACK_ROOT"]) / "KoreChat"))

from app import database as db


class DatabaseRegressionTests(unittest.TestCase):
    def test_message_append_persists_telemetry_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                db.reset_runtime_state()
                with patch.dict(db.cfg, {"data_dir": str(Path(tmp))}):
                    db.init_db()
                    conversation = db.conversation_create("webchat", subject="Test")
                    message = db.message_append(
                        conversation_id=conversation["id"],
                        direction="outbound",
                        content="Response",
                        metadata={"telemetry": {"tokens_per_second": "12.5"}},
                    )
                    with db._conn() as connection:
                        columns = [row["name"] for row in connection.execute("PRAGMA table_info(messages)")]
            finally:
                db.reset_runtime_state()

        metadata = json.loads(message["metadata"])
        self.assertEqual(metadata["telemetry"], {"tokens_per_second": "12.5"})
        self.assertEqual(metadata["direction"], "outbound")
        self.assertEqual(metadata["tags"], ["outbound"])
        self.assertIn("created_at", metadata)
        self.assertEqual(columns, ["id", "conversation_id", "content", "metadata"])

    def test_message_tags_include_direction_and_supplied_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_db_dir = Path(tmp)

            try:
                db.reset_runtime_state()
                with patch.dict(db.cfg, {"data_dir": str(temp_db_dir)}):
                    db.init_db()
                    conversation = db.conversation_create("webchat", subject="Test")
                    message = db.message_append(
                        conversation_id = conversation["id"],
                        direction       = "inbound",
                        content         = "/help",
                        tags            = ["slashcommand", "inbound", ""],
                    )
            finally:
                db.reset_runtime_state()

        self.assertEqual(message["tags"], ["inbound", "slashcommand"])

    def test_conversation_get_preserves_malformed_scratchpad_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_db_dir = Path(tmp)

            try:
                db.reset_runtime_state()
                with patch.dict(db.cfg, {"data_dir": str(temp_db_dir)}):
                    db.init_db()
                    conversation = db.conversation_create("webchat", subject="Test")
                    with db._conn() as connection:
                        connection.execute(
                            "UPDATE conversations SET scratchpad = ? WHERE id = ?",
                            ('{"broken": ', conversation["id"]),
                        )

                    loaded = db.conversation_get(conversation["id"])
            finally:
                db.reset_runtime_state()

        self.assertEqual(loaded["scratchpad"], {})
        self.assertEqual(loaded["scratchpad_raw"], '{"broken": ')
        self.assertIn("scratchpad JSON decode failed", loaded["scratchpad_parse_error"])

    def test_conversation_get_preserves_malformed_datasets_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_db_dir = Path(tmp)

            try:
                db.reset_runtime_state()
                with patch.dict(db.cfg, {"data_dir": str(temp_db_dir)}):
                    db.init_db()
                    conversation = db.conversation_create("webchat", subject="Test")
                    with db._conn() as connection:
                        connection.execute(
                            "UPDATE conversations SET datasets = ? WHERE id = ?",
                            ('{"broken": ', conversation["id"]),
                        )

                    loaded = db.conversation_get(conversation["id"])
            finally:
                db.reset_runtime_state()

        self.assertEqual(loaded["datasets"], {})
        self.assertEqual(loaded["datasets_raw"], '{"broken": ')
        self.assertIn("datasets JSON decode failed", loaded["datasets_parse_error"])

    def test_conversation_clear_history_resets_model_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_db_dir = Path(tmp)

            try:
                db.reset_runtime_state()
                with patch.dict(db.cfg, {"data_dir": str(temp_db_dir)}):
                    db.init_db()
                    conversation = db.conversation_create("webchat", subject="Test")
                    conversation_id = conversation["id"]
                    db.message_append(conversation_id, "inbound", "Old prompt")
                    db.conversation_update(
                        conversation_id,
                        thread_summary     = "Old summary",
                        background_context = "Old tool context",
                        token_estimate     = 1234,
                        turn_count         = 7,
                    )
                    db.conversation_set_input_history(conversation_id, ["Old prompt"])

                    cleared = db.conversation_clear_history(conversation_id)
                    loaded  = db.conversation_get_with_messages(conversation_id)
                    remaining_messages = db.message_list(conversation_id)
            finally:
                db.reset_runtime_state()

        self.assertTrue(cleared)
        self.assertEqual(loaded["messages"], [])
        self.assertEqual(remaining_messages, [])
        self.assertEqual(loaded["thread_summary"], "")
        self.assertEqual(loaded["background_context"], "")
        self.assertEqual(loaded["input_history"], [])
        self.assertEqual(loaded["token_estimate"], 0)
        self.assertEqual(loaded["turn_count"], 0)

    def test_init_db_migrates_legacy_datasets_out_of_scratchpad(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_db_dir = Path(tmp)

            try:
                db.reset_runtime_state()
                with patch.dict(db.cfg, {"data_dir": str(temp_db_dir)}):
                    connection = sqlite3.connect(temp_db_dir / "korechat.db")
                    try:
                        connection.execute(
                            """
                            CREATE TABLE conversations (
                                id INTEGER PRIMARY KEY AUTOINCREMENT,
                                channel_type TEXT NOT NULL DEFAULT 'webchat',
                                profile TEXT NOT NULL DEFAULT 'admin',
                                status TEXT NOT NULL DEFAULT 'active',
                                subject TEXT,
                                protected INTEGER NOT NULL DEFAULT 0,
                                external_id TEXT,
                                thread_summary TEXT NOT NULL DEFAULT '',
                                scratchpad TEXT NOT NULL DEFAULT '{}',
                                input_history TEXT NOT NULL DEFAULT '[]',
                                background_context TEXT NOT NULL DEFAULT '',
                                token_estimate INTEGER NOT NULL DEFAULT 0,
                                turn_count INTEGER NOT NULL DEFAULT 0,
                                last_activity_at TEXT NOT NULL,
                                created_at TEXT NOT NULL,
                                updated_at TEXT NOT NULL
                            )
                            """
                        )
                        connection.execute(
                            "INSERT INTO conversations (channel_type, profile, status, subject, thread_summary, scratchpad, input_history, background_context, token_estimate, turn_count, last_activity_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (
                                "webchat",
                                "admin",
                                "active",
                                "Legacy",
                                "",
                                '{"topic": "alpha", "__datasets": {"feed_items_raw": {"dataset_id": "ds_1", "count": 2}}}',
                                "[]",
                                "",
                                0,
                                0,
                                "2026-05-30T00:00:00+00:00",
                                "2026-05-30T00:00:00+00:00",
                                "2026-05-30T00:00:00+00:00",
                            ),
                        )
                        connection.execute(
                            """
                            CREATE TABLE messages (
                                id INTEGER PRIMARY KEY AUTOINCREMENT,
                                conversation_id INTEGER NOT NULL,
                                direction TEXT NOT NULL,
                                content TEXT NOT NULL,
                                sender_display TEXT NOT NULL DEFAULT '',
                                status TEXT NOT NULL DEFAULT 'received',
                                delivery_eligible INTEGER NOT NULL DEFAULT 1,
                                metadata TEXT NOT NULL DEFAULT '{}',
                                tags TEXT NOT NULL DEFAULT '[]',
                                summarised INTEGER NOT NULL DEFAULT 0,
                                created_at TEXT NOT NULL
                            )
                            """
                        )
                        connection.execute(
                            "INSERT INTO messages (conversation_id, direction, content, sender_display, status, delivery_eligible, metadata, tags, summarised, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (1, "outbound", "Legacy reply", "agent", "sent", 1, '{"telemetry":{"tokens_per_second":"9.5"}}', '["outbound","legacy"]', 1, "2026-05-30T00:01:00+00:00"),
                        )
                        connection.commit()
                    finally:
                        connection.close()

                    db.init_db()
                    loaded = db.conversation_get(1)
                    messages = db.message_list(1)
            finally:
                db.reset_runtime_state()

        self.assertEqual(loaded["scratchpad"], {"topic": "alpha"})
        self.assertEqual(loaded["datasets"], {"feed_items_raw": {"dataset_id": "ds_1", "count": 2}})
        self.assertEqual(messages[0]["direction"], "outbound")
        self.assertEqual(messages[0]["tags"], ["outbound", "legacy"])
        self.assertEqual(messages[0]["summarised"], 1)
        self.assertEqual(json.loads(messages[0]["metadata"])["telemetry"]["tokens_per_second"], "9.5")


class MessageWindowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(db.cfg, {"data_dir": tmp.name}))
        db.reset_runtime_state()
        self.addCleanup(db.reset_runtime_state)
        db.init_db()
        self.key = db.conversation_create("webchat", subject="Window", external_id="webchat_w")["id"]

    def test_email_replay_and_delayed_draft_leave_second_event_pending(self):
        from app.api.routes_messages import append_message, MessageAppendRequest
        def receive(text):
            return append_message(self.key, MessageAppendRequest(
                direction="inbound", content=text, metadata={"email_import_key": text},
                response_payload={"correlate_reply": True}))
        first = receive("first")
        event = db.event_claim_next("agent")
        second = receive("second")
        self.assertEqual(receive("first")["id"], first["id"])
        answer = MessageAppendRequest(direction="outbound", content="answer", status="draft",
                                      metadata={"reply_to": first["id"], "email_import_key": "answer:1"})
        self.assertEqual(append_message(self.key, answer)["id"], append_message(self.key, answer)["id"])
        db.event_complete(event["id"])
        self.assertTrue(db.conversation_has_unanswered_inbound(self.key))
        self.assertEqual(json.loads(db.event_claim_next("agent")["payload"])["inbound_id"], second["id"])
        self.assertIsNone(db.event_claim_next("agent"))
        self.assertEqual([m["content"] for m in db.message_list(self.key, through_id=first["id"])], ["first"])

    def test_error_is_not_an_answer_when_event_fails(self):
        msg = db.message_append(self.key, "inbound", "Question", response_payload={"correlate_reply": True})
        event = db.event_claim_next("agent")
        db.message_append(self.key, "outbound", "Failed", status="suppressed",
                          delivery_eligible=False, metadata={"failed_reply_to": msg["id"]})
        db.event_complete(event["id"], "failed")
        self.assertTrue(db.conversation_has_unanswered_inbound(self.key))
        db.message_append(self.key, "outbound", "Answer", status="draft", metadata={"reply_to": msg["id"]})
        self.assertFalse(db.conversation_has_unanswered_inbound(self.key))

    def test_draft_filter_precedes_pagination(self):
        for i in range(202):
            db.message_append(self.key, "outbound", str(i), status="draft" if i in (0, 201) else "sent")
        drafts = db.message_list(self.key, direction="outbound", status="draft")
        self.assertEqual([m["content"] for m in drafts], ["0", "201"])

    def test_newest_window_keeps_chronology_and_decodes_only_requested_rows(self):
        from app.db import messages
        with db._conn() as conn:
            conn.executemany(
                "INSERT INTO messages (conversation_id, content, metadata) VALUES (?,?,?)",
                [(self.key, str(i), json.dumps({"direction": "inbound" if i % 2 else "outbound"}))
                 for i in range(1, 1002)],
            )
        with patch.object(messages, "_message_to_dict", wraps=messages._message_to_dict) as decode:
            rows = db.message_list(self.key, latest=True, limit=500)
            self.assertEqual(decode.call_count, 500)
        self.assertEqual([rows[0]["content"], rows[-1]["content"]], ["502", "1001"])
        self.assertEqual(db.message_list(self.key, limit=1)[0]["content"], "1")
        self.assertEqual(db.message_list(self.key, latest=True, through_id=501)[-1]["content"], "501")
        self.assertEqual(db.conversation_get_detail(self.key)["messages"][-1]["content"], "1001")
        self.assertEqual(db.conversation_get_turns_by_external_id("webchat_w")[-1]["content"], "1001")

    def test_overlapping_prompts_have_independent_events_and_replies(self):
        prompts = [db.message_append(self.key, "inbound", text, response_payload={"correlate_reply": True})
                   for text in ("one", "two")]
        for prompt in prompts:
            event = db.event_claim_next("agent")
            self.assertEqual(json.loads(event["payload"])["inbound_id"], prompt["id"])
            db.message_append(self.key, "outbound", prompt["content"], metadata={"reply_to": prompt["id"]})
            db.clear_pending_response_needed_events(self.key)
            db.event_complete(event["id"])
        self.assertIsNone(db.event_claim_next("agent"))
        for prompt in prompts:
            replies = db.message_list(self.key, "outbound", after_id=prompt["id"], reply_to=prompt["id"])
            self.assertEqual([m["content"] for m in replies], [prompt["content"]])

    def test_archived_messages_stay_visible_in_audit_history(self):
        msg = db.message_append(self.key, "inbound", "original")
        db.conversation_update(self.key, background_context="summary", summarised_ids=[msg["id"]])
        self.assertEqual(db.message_list(self.key, summarised=False), [])
        self.assertEqual(db.message_list(self.key)[0]["summarised"], 1)

    def test_invalid_metadata_does_not_break_message_filters(self):
        with db._conn() as conn:
            conn.execute(
                "INSERT INTO messages (conversation_id, content, metadata) VALUES (?,?,?)",
                (self.key, "legacy", "invalid"),
            )
        rows = db.message_list(self.key, summarised=False)
        self.assertEqual(rows[0]["content"], "legacy")
        self.assertEqual(db.message_list(self.key, direction="outbound"), [])


class ChatApiTestCase(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from app.api import app

        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(db.cfg, {"data_dir": tmp}))
        # Close TestClient worker connections before removing SQLite files on Windows.
        connect = sqlite3.connect

        def tracked_connect(path):
            connection = connect(path, check_same_thread=False)
            self.addCleanup(connection.close)
            return connection

        self.enterContext(patch("app.db.common.sqlite3.connect", tracked_connect))
        db.reset_runtime_state()
        self.addCleanup(db.reset_runtime_state)
        db.init_db()
        self.client = TestClient(app)
        self.addCleanup(self.client.close)


class AgentVersionTests(ChatApiTestCase):
    def test_upgrade_defaults_existing_conversation_and_queued_work_to_v1(self):
        key = db.conversation_create("webchat")["id"]
        db.event_create(key, "compress_needed")
        with db._conn() as conn:
            conn.execute("DROP TRIGGER immutable_agent_version")
            conn.execute("ALTER TABLE conversations DROP COLUMN agent_version")
            conn.execute("PRAGMA user_version = 2")
        db.init_db()
        self.assertEqual(db.conversation_get(key)["agent_version"], 1)
        self.assertIsNone(db.event_claim_next("agent2"))
        self.assertEqual(db.event_claim_next("agent")["conversation_id"], key)
        with self.assertRaises(sqlite3.IntegrityError), db._conn() as conn:
            conn.execute("UPDATE conversations SET agent_version=2")

    def test_create_filter_and_immutable_external_id(self):
        self.assertEqual(self.client.get("/status").json()["agent_versions"], [1, 2])
        url = "/api/conversations"
        body = {"channel_type": "webchat", "external_id": "webchat2_demo"}
        for invalid in (True, "2", 2.0, None, 0, 3):
            self.assertEqual(self.client.post(url, json={**body, "agent_version": invalid}).status_code, 422)
        second = self.client.post(url, json={**body, "agent_version": 2}).json()
        self.assertEqual(second["agent_version"], 2)
        self.assertEqual(self.client.post(url, json=body).status_code, 409)
        first = self.client.post("/conversations", json={"channel_type": "webchat"}).json()
        self.assertEqual(first["agent_version"], 1)
        self.assertEqual(len(self.client.get(url).json()), 2)
        self.assertEqual(self.client.get(url + "?agent_version=2&limit=1").json(), [second])
        self.assertEqual(self.client.get(url + "?agent_version=3").status_code, 422)
        path = f"{url}/{second['id']}"
        self.assertEqual(self.client.patch(path, json={"agent_version": 1, "subject": "bad"}).status_code, 422)
        self.assertIsNone(db.conversation_get(second["id"])["subject"])
        self.assertEqual(self.client.patch(path + "?agent_version=2", json={"subject": "ok"}).json()["agent_version"], 2)

    def test_mismatched_guards_block_reads_and_writes(self):
        key = db.conversation_create("webchat", external_id="webchat2_guard", agent_version=2)["id"]
        message = db.message_append(key, "inbound", "hello")
        event = db.event_create(key, "compress_needed")
        path = f"/api/conversations/{key}"
        external = "/conversations/by-external-id/webchat2_guard"
        for url in (path, path + "/detail", path + "/messages", path + "/input-history",
                    external, external + "/turns", f"/events?conversation_id={key}"):
            with self.subTest(url=url):
                sep = "&" if "?" in url else "?"
                self.assertEqual(self.client.get(url + sep + "agent_version=1").status_code, 404)
                self.assertEqual(self.client.get(url + sep + "agent_version=2").status_code, 200)
        for method, url, body in (
            ("PATCH", path, {"subject": "bad"}),
            ("PATCH", path + "/input-history", {"text": "bad"}),
            ("POST", path + "/messages", {"direction": "outbound", "content": "bad"}),
            ("POST", path + "/turns", {"inbound_content": "bad", "outbound_content": "bad"}),
            ("PATCH", f"/messages/{message['id']}", {"status": "bad"}),
            ("POST", "/events", {"conversation_id": key, "event_type": "compress_needed"}),
            ("POST", f"/events/{event['id']}/complete", {}),
            ("DELETE", path + "/history", None),
            ("DELETE", path, None),
        ):
            with self.subTest(method=method, url=url):
                response = self.client.request(method, url + "?agent_version=1", json=body)
                self.assertEqual(response.status_code, 404)
        self.assertEqual(db.message_list(key), [message])
        self.assertEqual(db.event_list(key), [event])
        self.assertIsNone(db.conversation_get(key)["subject"])

    def test_claims_partition_response_compression_and_closure_before_priority(self):
        one = db.conversation_create("email")["id"]
        two = db.conversation_create("email", agent_version=2)["id"]
        db.event_create(two, "outbound_ready", priority=100)
        db.event_create(None, "compress_needed", priority=100)
        for key in (one, two):
            db.message_append(key, "inbound", "old")
            target = db.message_append(key, "inbound", "target")
            db.message_append(key, "inbound", "later")
            db.event_create(key, "response_needed", priority=key, payload={"inbound_id": target["id"]})
            db.event_create(key, "compress_needed")
            db.event_create(key, "conversation_closed")
        for worker, key in (("agent", one), ("agent2", two)):
            url = "/api/events/next?claimed_by=" + worker
            response = self.client.get(url).json()
            self.assertEqual(response["conversation_id"], key)
            self.assertEqual([m["content"] for m in response["conversation"]["messages"]], ["target"])
            for kind in ("compress_needed", "conversation_closed"):
                event = self.client.get(url).json()
                self.assertEqual((event["conversation_id"], event["event_type"]), (key, kind))
                self.assertEqual(len(event["conversation"]["messages"]), 3)
            self.assertEqual(self.client.get(url).status_code, 204)
        self.assertEqual(db.event_claim_next("korecomms")["conversation_id"], two)
        self.assertEqual(db.event_claim_next("other")["event_type"], "compress_needed")


class RetentionTests(ChatApiTestCase):
    path = "/api/maintenance/retention"

    def age(self, key):
        with db._conn() as conn:
            conn.execute("UPDATE conversations SET last_activity_at='2001-01-01' WHERE id=?", (key,))

    def test_upgrade_preserves_flags_and_applies_saved_cutoff(self):
        kept = db.conversation_create("webchat", subject="webchat x", external_id="webchat_x", protected=True)
        other = db.conversation_create("email", subject="Named", protected=False)
        with db._conn() as conn:
            conn.execute("DROP TABLE retention")
            conn.execute("PRAGMA user_version = 1")
            conn.execute("UPDATE conversations SET last_activity_at=datetime('now', '-4 days')")
        db.init_db()
        self.assertEqual(db.retention_preview(), {"days": 7, "protected_count": 0, "candidates": []})
        db.retention_update(3)
        self.assertEqual(db.retention_preview()["protected_count"], 1)
        self.assertEqual(db.retention_cleanup(), [other["id"]])
        self.assertTrue(db.conversation_get(kept["id"])["protected"])

    def test_persistent_policy_explicit_protection_and_legacy_routes(self):
        self.assertEqual(self.client.get(self.path).json()["days"], 7)
        for days in [True, 2, 0, 31]:
            self.assertEqual(self.client.patch(self.path, json={"days": days}).status_code, 422)
        key = db.conversation_create("email", subject="Named thread", external_id="email_1")["id"]
        self.assertFalse(db.conversation_update(key, subject="Renamed")["protected"])
        self.age(key)
        for prefix in ["", "/api"]:
            response = self.client.post(prefix + "/maintenance/default-chat-cull",
                                        json={"max_default_chat_age_days": 1})
            self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.patch(self.path, json={"days": 30}).json()["candidates"][0]["id"], key)
        self.client.patch(f"/api/conversations/{key}", json={"protected": True})
        db.reset_runtime_state()
        db.init_db()
        self.assertEqual(self.client.get(self.path).json(), {"days": 30, "protected_count": 1, "candidates": []})
        self.client.patch(f"/api/conversations/{key}", json={"protected": False})
        self.assertEqual(db.conversation_get(key)["last_activity_at"], "2001-01-01")

    def test_preview_and_cleanup_recheck_scope_and_work(self):
        keys = [db.conversation_create("email")["id"] for _ in range(10)]
        for key in keys:
            self.age(key)
        preview = self.client.get(self.path).json()
        self.assertEqual(len(preview["candidates"]), len(keys))
        db.conversation_update(keys[1], protected=True)
        db.message_append(keys[2], "outbound", "recent", status="sent")
        db.event_create(keys[3], "outbound_ready")
        db.event_claim_next("korecomms")
        db.event_create(keys[4], "response_needed")
        db.message_append(keys[5], "outbound", "unsent", status="draft")
        db.conversation_update(keys[6], status="agent_processing")
        db.conversation_update(keys[7], status="waiting_agent")
        db.message_append(keys[8], "outbound", "queued", status="pending")
        for key in keys[5:9]:
            self.age(key)
        self.assertEqual([row["id"] for row in db.retention_preview()["candidates"]], [keys[0], keys[-1]])
        url = self.path + "/cleanup"
        self.assertEqual(self.client.post(url, json={"days": 1, "ids": keys}).status_code, 409)
        self.assertEqual(self.client.post(url, json={"days": 7, "ids": []}).json()["deleted_count"], 0)
        with patch("app.api.routes_conversations.push_event") as push:
            result = self.client.post(url, json={"days": 7, "ids": keys[:-1]})
            push.assert_called_once_with("conv_deleted", keys[0])
        self.assertEqual(result.json(), {"deleted_count": 1, "deleted_ids": [keys[0]]})
        self.assertEqual(len(db.conversation_list()), 9)
        event = db.event_claim_next("korecomms")
        self.assertEqual(json.loads(event["payload"]), {"conversation_id": keys[0], "external_id": ""})
        self.assertIsNone(event["conversation_id"])

    def test_only_internal_deletion_is_claimable_and_retried(self):
        key = db.conversation_create("email", external_id="mail_1", protected=True)["id"]
        payload = {"conversation_id": key, "external_id": "mail_1"}
        for route in ["/events", "/api/events"]:
            result = self.client.post(route, json={"event_type": "conversation_deleted", "payload": payload})
            self.assertEqual(result.status_code, 422)
        self.assertEqual(self.client.delete(f"/api/conversations/{key}").status_code, 204)
        self.assertEqual(self.client.delete(f"/api/conversations/{key}").status_code, 404)
        for worker in ["agent", "other"]:
            self.assertEqual(self.client.get(f"/events/next?claimed_by={worker}").status_code, 204)
        url = "/events/next?claimed_by=korecomms"
        event = self.client.get(url).json()
        self.assertEqual(event["event_type"], "conversation_deleted")
        self.assertIsNone(event["conversation_id"])
        self.assertEqual(json.loads(event["payload"]), payload)
        self.assertEqual(self.client.get(url).status_code, 204)
        with db._conn() as conn:
            conn.execute("UPDATE events SET claimed_at='2001-01-01'")
        self.assertEqual(db.release_stale_claims(), 1)
        self.assertEqual(self.client.get(url).json()["id"], event["id"])
        self.client.post(f"/events/{event['id']}/complete", json={"status": "completed"})
        self.assertEqual(self.client.get(url).status_code, 204)

    def test_deletion_rolls_back_if_event_cannot_be_written(self):
        key = db.conversation_create("webchat")["id"]
        db.message_append(key, "outbound", "reply", status="sent")
        self.age(key)
        with db._conn() as conn:
            conn.execute("""CREATE TRIGGER block_delete_event BEFORE INSERT ON events
                            BEGIN SELECT RAISE(ABORT, 'blocked'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            db.retention_cleanup()
        self.assertEqual(db.message_list(key)[0]["content"], "reply")
        self.assertIsNotNone(db.conversation_get(key))

    def test_reaper_waits_an_hour_then_notifies(self):
        from app.runtime import reaper
        from unittest.mock import Mock

        stop = Mock()
        key = db.conversation_create("webchat")["id"]
        self.age(key)
        with patch.object(reaper, "time") as clock, patch.object(reaper, "push_event") as push:
            clock.monotonic.return_value = 0
            ticks = iter([60, 3599, 3600])

            def wait(seconds):
                self.assertEqual(seconds, 60)
                now = next(ticks, None)
                if now is None:
                    return True
                self.assertIsNotNone(db.conversation_get(key))
                clock.monotonic.return_value = now
                return False

            stop.wait.side_effect = wait
            reaper.reaper_loop(stop)
            push.assert_called_once_with("conv_deleted", key)
        self.assertIsNone(db.conversation_get(key))


if __name__ == "__main__":
    unittest.main()
