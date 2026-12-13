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


if __name__ == "__main__":
    unittest.main()
