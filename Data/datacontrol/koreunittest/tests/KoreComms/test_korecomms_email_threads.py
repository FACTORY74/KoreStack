# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Tests lazy, per-sender email reply conversations for newsletter deliveries.
# ====================================================================================================

from __future__ import annotations

import queue
import sys
import tempfile
import unittest
from email.message import EmailMessage
import os
from pathlib import Path
from unittest.mock import MagicMock, patch


COMMS_ROOT = Path(os.environ["KORESTACK_ROOT"]) / "KoreComms"
if str(COMMS_ROOT) not in sys.path:
    sys.path.insert(0, str(COMMS_ROOT))

from app import database
from app import poller
from app import server
from app.email_contract import EmailSchemaError, build_email_received_event, build_email_send_command
from app.email_processing import extract_latest_reply
from app.interfaces.classic_email.adapter import ClassicEmailInterface
from app.interfaces.gmail.adapter import GmailInterface


def _close_pool() -> None:
    while True:
        try:
            database._CONNECTION_POOL.get_nowait().close()
        except queue.Empty:
            return


class KoreCommsEmailThreadTests(unittest.TestCase):
    def test_legacy_conversation_gets_name_before_index(self):
        import sqlite3
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE conversations(id TEXT, interface_id TEXT, kc_chat_id TEXT, external_thread_id TEXT)")
        db.execute("INSERT INTO conversations VALUES ('id', 'iface', 'chat', 'thread')")
        database._ensure_schema(db)
        self.assertEqual(db.execute("SELECT chat_name FROM conversations").fetchone()[0], "thread")
        self.assertTrue(db.execute("SELECT 1 FROM sqlite_master WHERE name='idx_convs_name'").fetchone())

    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self._old_data_dir = database.cfg["data_dir"]
        _close_pool()
        database.cfg["data_dir"] = self._directory.name
        database._DB_PATH = None
        database._SCHEMA_READY = False

    def tearDown(self) -> None:
        _close_pool()
        database.cfg["data_dir"] = self._old_data_dir
        database._DB_PATH = None
        database._SCHEMA_READY = False
        self._directory.cleanup()

    def test_html_only_email_body_is_used(self) -> None:
        message = EmailMessage()
        message.set_content("<p>Please send details about Acme.</p>", subtype="html")

        self.assertEqual(ClassicEmailInterface._body(message), "Please send details about Acme.")

    def test_latest_reply_excludes_quoted_history(self) -> None:
        bodies = (
            (
                "The next step is a pilot.\n\n"
                "On Tue, 2 Dec 2026, hello@example.com wrote:\n"
                "> Here are the original details.\n> More quoted text.",
                "The next step is a pilot.",
            ),
            (
                "I agree.\n\n"
                "-----Original Message-----\n"
                "From: sender@example.com\n"
                "Sent: Tuesday, December 2, 2026\n"
                "To: receiver@example.com\n"
                "Subject: Starting a business\n"
                "Old message",
                "I agree.",
            ),
            ("A standalone email stays intact.", "A standalone email stays intact."),
        )
        for body, expected in bodies:
            with self.subTest(body=body):
                self.assertEqual(extract_latest_reply(body), expected)

    def test_reply_reference_keeps_the_original_thread_identifier(self) -> None:
        raw = (
            b"From: Person <person@example.com>\r\n"
            b"Subject: Re: Newsletter\r\n"
            b"Message-ID: <new@example.com>\r\n"
            b"References: <original@example.com> <agent@example.com>\r\n"
            b"In-Reply-To: <agent@example.com>\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
            b"Please tell me more."
        )

        data = ClassicEmailInterface(1, "Mail", {})._message_data("imap:1:1", raw)

        self.assertEqual(data["event_type"], "email.received")
        self.assertEqual(data["message"]["external_thread_id"], "<original@example.com>")
        self.assertEqual(data["message"]["reply_references"], ["<original@example.com>", "<agent@example.com>", "<agent@example.com>"])

    def test_reply_to_is_used_as_sender(self) -> None:
        raw = (
            b"From: Website <hello@factory74.com>\r\n"
            b"Reply-To: reader@example.com\r\n"
            b"Subject: Article question\r\n"
            b"Message-ID: <form-1@factory74.com>\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
            b"What happened next?"
        )

        data = ClassicEmailInterface(1, "Mail", {})._message_data("imap:1:1", raw)

        self.assertEqual(data["message"]["sender"], "reader@example.com")
        self.assertEqual(data["message"]["reply_to"], "reader@example.com")

    def test_inbound_event_exposes_addressing_and_selected_mime_type(self) -> None:
        raw = (
            b"From: Sender <sender@example.com>\r\n"
            b"To: recipient@example.com\r\n"
            b"Cc: copy@example.com\r\n"
            b"Subject: Contract fields\r\n"
            b"Message-ID: <message@example.com>\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
            b"Message body."
        )

        event = ClassicEmailInterface(7, "Support", {})._message_data("imap:7:1", raw)
        message = event["message"]

        self.assertNotIn("schema_version", event)
        self.assertEqual(event["source"]["connection_name"], "Support")
        self.assertEqual(message["from"], "Sender <sender@example.com>")
        self.assertEqual(message["to"], ["recipient@example.com"])
        self.assertEqual(message["cc"], ["copy@example.com"])
        self.assertEqual(message["content_type"], "text/plain")
        self.assertEqual(message["headers"]["message_id"], "<message@example.com>")

    def test_email_send_command_schema_requires_a_recipient(self) -> None:
        command = build_email_send_command(
            recipient="reader@example.com",
            subject="Hello",
            content="Message",
            content_type="text/plain",
        )
        self.assertEqual(command["event_type"], "email.send")
        self.assertNotIn("schema_version", command)

        with self.assertRaises(EmailSchemaError):
            build_email_send_command(
                recipient="",
                subject="Hello",
                content="Message",
                content_type="text/plain",
            )

    def test_classic_email_send_validates_before_connecting(self) -> None:
        adapter = ClassicEmailInterface(1, "Mail", {})

        with self.assertRaises(EmailSchemaError):
            adapter._send("", "Hello", "Message")

    def test_gmail_poll_emits_the_shared_email_received_event(self) -> None:
        adapter = GmailInterface(8, "Gmail", {})
        service = MagicMock()
        messages = service.users.return_value.messages.return_value
        messages.list.return_value.execute.return_value = {"messages": [{"id": "gmail-1"}]}
        messages.get.return_value.execute.return_value = {
            "id": "gmail-1",
            "threadId": "thread-1",
            "payload": {
                "mimeType": "text/plain",
                "body": {"data": "SGVsbG8="},
                "headers": [
                    {"name": "From", "value": "Person <person@example.com>"},
                    {"name": "Reply-To", "value": "reply@example.com"},
                    {"name": "To", "value": "receiver@example.com"},
                    {"name": "Subject", "value": "Hello"},
                ],
            },
        }

        with patch.object(adapter, "_decrypt_config", return_value={"refresh_token": "token"}), \
             patch.object(adapter, "_build_service", return_value=service), \
             patch.object(database, "external_message_exists", return_value=False), \
             patch.object(database, "interface_update"):
            events = adapter.poll()

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "email.received")
        self.assertEqual(events[0]["source"]["connection_type"], "gmail")
        self.assertEqual(events[0]["message"]["sender"], "reply@example.com")
        self.assertEqual(events[0]["message"]["to"], ["receiver@example.com"])
        self.assertEqual(events[0]["message"]["content"], "Hello")

    def test_email_poller_rejects_unrecognized_received_events(self) -> None:
        with self.assertRaises(EmailSchemaError):
            poller._forward_message({"id": 1, "type": "classic_email"}, {})

    def test_conversation_delivery_form_uses_the_inbound_reply_address(self) -> None:
        interface_id = database.interface_create("classic_email", "Mail", {})
        conversation_id = database.conversation_create(interface_id)
        database.external_message_create(
            conversation_id,
            "imap:1:reply",
            "inbound",
            "Website <hello@factory74.com>",
        )

        conv = database.conversation_get(conversation_id)
        assert conv is not None
        self.assertEqual(
            server._delivery_recipient_for(conv, {"type": "classic_email"}),
            "hello@factory74.com",
        )
        self.assertEqual(
            server._delivery_recipient_for(
                {**conv, "delivery_recipient": "saved@example.com"},
                {"type": "classic_email"},
            ),
            "saved@example.com",
        )

    def test_connection_duplication_removes_credentials(self) -> None:
        copied = server._duplicate_connection_config({
            "config_json": """{
                "incoming_host": "imap.example.com",
                "incoming_password": "encrypted-incoming",
                "outgoing_password": "encrypted-outgoing",
                "bot_token": "encrypted-token",
                "client_id": "encrypted-client-id",
                "client_secret": "encrypted-client-secret",
                "refresh_token": "encrypted-refresh-token",
                "password": "encrypted-sftp-password",
                "send_poll_interval": 30
            }""",
        })

        self.assertEqual(copied["incoming_host"], "imap.example.com")
        self.assertEqual(copied["send_poll_interval"], 30)
        for key in (
            "incoming_password",
            "outgoing_password",
            "bot_token",
            "client_id",
            "client_secret",
            "refresh_token",
            "password",
        ):
            self.assertNotIn(key, copied)

    def test_own_address_with_foreign_reply_to_is_not_self_sent(self) -> None:
        cfg = {"incoming_username": "hello@factory74.com", "outgoing_from": "hello@factory74.com"}
        form_mail = EmailMessage()
        form_mail["From"] = "Website <hello@factory74.com>"
        form_mail["Reply-To"] = "reader@example.com"
        own_mail = EmailMessage()
        own_mail["From"] = "hello@factory74.com"
        auto_reply = EmailMessage()
        auto_reply["From"] = "hello@factory74.com"
        auto_reply["Reply-To"] = "reader@example.com"
        auto_reply["X-KoreComms-Auto-Reply"] = "1"

        self.assertFalse(ClassicEmailInterface._is_self_sent(form_mail, cfg))
        self.assertTrue(ClassicEmailInterface._is_self_sent(own_mail, cfg))
        self.assertTrue(ClassicEmailInterface._is_self_sent(auto_reply, cfg))

    def test_newsletter_replies_create_one_conversation_per_sender(self) -> None:
        interface_id = database.interface_create("classic_email", "Mail", {})
        source_id = database.conversation_create(interface_id, chat_name="daily-newsletter")
        publication_id = database.email_publication_create(
            source_conversation_id = source_id,
            interface_id           = interface_id,
            subject                = "Daily newsletter",
            body                   = "Original newsletter content",
            deliveries             = [{"recipient": "alice@example.com", "message_id": "<newsletter-1@example.com>"}],
        )
        assert publication_id is not None

        delivery = database.email_delivery_find_by_references(interface_id, ["<newsletter-1@example.com>"])
        assert delivery is not None
        alice, alice_created = database.email_reply_conversation_get_or_create(interface_id, delivery, "Alice <alice@example.com>")
        alice_again, alice_again_created = database.email_reply_conversation_get_or_create(interface_id, delivery, "alice@example.com")
        bob, bob_created = database.email_reply_conversation_get_or_create(interface_id, delivery, "bob@example.com")

        self.assertTrue(alice_created)
        self.assertFalse(alice_again_created)
        self.assertTrue(bob_created)
        self.assertEqual(alice["id"], alice_again["id"])
        self.assertNotEqual(alice["id"], bob["id"])
        self.assertTrue(alice["external_thread_id"].startswith("newsletter-thread:"))
        self.assertEqual(database.email_reply_anchor(alice["id"]), "<newsletter-1@example.com>")
        self.assertEqual(delivery["body"], "Original newsletter content")

        database.external_message_create(alice["id"], "imap:1:reply", "inbound", "Alice <alice@example.com>")
        adapter = ClassicEmailInterface(interface_id, "Mail", {})
        with patch.object(adapter, "_send", return_value="<agent-1@example.com>") as send:
            adapter.route_reply(alice["id"], "Here are the details.")
        self.assertEqual(send.call_args.kwargs["in_reply_to"], "<newsletter-1@example.com>")

    def test_first_reply_seeds_original_newsletter_once(self) -> None:
        interface_id = database.interface_create("classic_email", "Mail", {})
        source_id = database.conversation_create(interface_id, chat_name="daily-newsletter")
        database.email_publication_create(
            source_conversation_id = source_id,
            interface_id           = interface_id,
            subject                = "Daily newsletter",
            body                   = "Original newsletter content",
            deliveries             = [{"recipient": "alice@example.com", "message_id": "<newsletter-1@example.com>"}],
        )
        messages = [
            build_email_received_event(
                connection_id=interface_id,
                connection_name="Mail",
                connection_type="classic_email",
                message={
                    "external_message_id": "imap:1:1",
                    "external_thread_id": "<newsletter-1@example.com>",
                    "reply_references": ["<newsletter-1@example.com>"],
                    "sender": "Alice <alice@example.com>",
                    "from": "Alice <alice@example.com>",
                    "reply_to": None,
                    "to": [],
                    "cc": [],
                    "subject": "Re: Daily newsletter",
                    "content": "Please send more details.",
                    "content_type": "text/plain",
                    "headers": {"message_id": None, "in_reply_to": None, "references": None, "date": None},
                },
            ),
            build_email_received_event(
                connection_id=interface_id,
                connection_name="Mail",
                connection_type="classic_email",
                message={
                    "external_message_id": "imap:1:2",
                    "external_thread_id": "<newsletter-1@example.com>",
                    "reply_references": ["<newsletter-1@example.com>"],
                    "sender": "Alice <alice@example.com>",
                    "from": "Alice <alice@example.com>",
                    "reply_to": None,
                    "to": [],
                    "cc": [],
                    "subject": "Re: Daily newsletter",
                    "content": "And please include pricing.",
                    "content_type": "text/plain",
                    "headers": {"message_id": None, "in_reply_to": None, "references": None, "date": None},
                },
            ),
        ]
        appended: list[dict] = []

        def append_message(**kwargs):
            appended.append(kwargs)
            return {"id": len(appended)}

        with patch.object(poller, "_resolve_kc_conversation", return_value={"id": 12}), \
             patch.object(poller.kc_client, "append_message", side_effect=append_message):
            for message in messages:
                poller._forward_message({"id": interface_id, "type": "classic_email"}, message)

        self.assertEqual([message["content"] for message in appended], [
            "Original newsletter content",
            "Please send more details.",
            "And please include pricing.",
        ])
        self.assertEqual(appended[0]["tags"], ["newsletter_context"])

    def test_email_reply_uses_existing_conversation_and_only_new_body(self) -> None:
        interface_id = database.interface_create("classic_email", "Mail", {})
        messages = [
            build_email_received_event(
                connection_id=interface_id,
                connection_name="Mail",
                connection_type="classic_email",
                message={
                    "external_message_id": "imap:1:original",
                    "external_thread_id": "<original@example.com>",
                    "reply_references": [],
                    "sender": "Dave <dave@example.com>",
                    "from": "Dave <dave@example.com>",
                    "reply_to": None,
                    "to": [],
                    "cc": [],
                    "subject": "Starting a business",
                    "content": "Give me ten ideas.",
                    "content_type": "text/plain",
                    "headers": {"message_id": "<original@example.com>", "in_reply_to": None, "references": None, "date": None},
                },
            ),
            build_email_received_event(
                connection_id=interface_id,
                connection_name="Mail",
                connection_type="classic_email",
                message={
                    "external_message_id": "imap:1:reply",
                    "external_thread_id": "<agent-reply@example.com>",
                    "reply_references": ["<agent-reply@example.com>"],
                    "sender": "Dave <dave@example.com>",
                    "from": "Dave <dave@example.com>",
                    "reply_to": None,
                    "to": [],
                    "cc": [],
                    "subject": "Re: Starting a business",
                    "content": "Focus on paid newsletters.\n\nOn Tue, 2 Dec 2026, agent@example.com wrote:\n> Give me ten ideas.",
                    "content_type": "text/plain",
                    "headers": {"message_id": "<reply@example.com>", "in_reply_to": "<agent-reply@example.com>", "references": "<agent-reply@example.com>", "date": None},
                },
            ),
        ]
        appended: list[dict] = []

        def append_message(**kwargs):
            appended.append(kwargs)
            return {"id": len(appended)}

        with patch.object(poller, "_resolve_kc_conversation", return_value={"id": 12}), \
             patch.object(poller.kc_client, "append_message", side_effect=append_message):
            for event in messages:
                poller._forward_message({"id": interface_id, "type": "classic_email"}, event)

        self.assertEqual([message["content"] for message in appended], [
            "Give me ten ideas.",
            "Focus on paid newsletters.",
        ])
        self.assertEqual([message["kc_conversation_id"] for message in appended], [12, 12])

    def test_unrelated_email_with_same_subject_starts_a_new_conversation(self) -> None:
        interface_id = database.interface_create("classic_email", "Mail", {})
        messages = [
            build_email_received_event(
                connection_id=interface_id,
                connection_name="Mail",
                connection_type="classic_email",
                message={
                    "external_message_id": "imap:1:first",
                    "external_thread_id": "<first@example.com>",
                    "reply_references": [],
                    "sender": "Dave <dave@example.com>",
                    "from": "Dave <dave@example.com>",
                    "reply_to": None,
                    "to": [],
                    "cc": [],
                    "subject": "Starting a business",
                    "content": "Give me ten ideas.",
                    "content_type": "text/plain",
                    "headers": {"message_id": "<first@example.com>", "in_reply_to": None, "references": None, "date": None},
                },
            ),
            build_email_received_event(
                connection_id=interface_id,
                connection_name="Mail",
                connection_type="classic_email",
                message={
                    "external_message_id": "imap:1:second",
                    "external_thread_id": "<second@example.com>",
                    "reply_references": [],
                    "sender": "Dave <dave@example.com>",
                    "from": "Dave <dave@example.com>",
                    "reply_to": None,
                    "to": [],
                    "cc": [],
                    "subject": "Starting a business",
                    "content": "A separate question.",
                    "content_type": "text/plain",
                    "headers": {"message_id": "<second@example.com>", "in_reply_to": None, "references": None, "date": None},
                },
            ),
        ]
        appended: list[dict] = []

        def append_message(**kwargs):
            appended.append(kwargs)
            return {"id": len(appended)}

        with patch.object(poller, "_resolve_kc_conversation", side_effect=[{"id": 12}, {"id": 13}]), \
             patch.object(poller.kc_client, "append_message", side_effect=append_message):
            for event in messages:
                poller._forward_message({"id": interface_id, "type": "classic_email"}, event)

        first = database.conversation_get_by_external_thread("<first@example.com>")
        second = database.conversation_get_by_external_thread("<second@example.com>")
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        assert first is not None and second is not None
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(
            [message["kc_conversation_id"] for message in appended],
            [12, 13],
        )

    def test_email_reply_fallback_prefers_references_then_latest_matching_thread(self) -> None:
        interface_id = database.interface_create("classic_email", "Mail", {})
        older_id = database.conversation_create(
            interface_id,
            external_thread_id="<older@example.com>",
            korechat_id="Starting a business",
        )
        database.external_message_create(older_id, "imap:1:older", "inbound", "Dave <dave@example.com>")
        newer_id = database.conversation_create(
            interface_id,
            external_thread_id="<newer@example.com>",
            korechat_id="Re: Starting a business",
        )
        database.external_message_create(newer_id, "imap:1:newer", "inbound", "dave@example.com")

        referenced = database.conversation_find_email_reply(
            interface_id,
            "Re: Starting a business",
            "Dave <dave@example.com>",
            ["<older@example.com>"],
        )
        recent = database.conversation_find_email_reply(
            interface_id,
            "Re: Starting a business",
            "Dave <dave@example.com>",
        )

        self.assertIsNotNone(referenced)
        self.assertIsNotNone(recent)
        assert referenced is not None and recent is not None
        self.assertEqual(referenced["id"], older_id)
        self.assertEqual(recent["id"], newer_id)
