"""Exercise original-message cleanup with entirely simulated mailboxes."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import call, patch

from jinja2 import Environment, FileSystemLoader

ROOT = Path(os.environ["KORESTACK_ROOT"])
sys.path.insert(0, str(ROOT / "KoreComms"))

from app.email_contract import validate_email_received
from app.interfaces.common.registry import build_adapter

RAW = b"From: sender@example.test\r\nMessage-ID: <original@example.test>\r\n\r\nHello"
FETCH = ("OK", [(b"11 (BODY[HEADER.FIELDS (MESSAGE-ID)] {44}", RAW), b" UID 23)"])


class ClassicCleanupTests(unittest.TestCase):
    def setUp(self):
        self.imap = self.enterContext(patch("imaplib.IMAP4_SSL")).return_value
        self.pop = self.enterContext(patch("poplib.POP3_SSL")).return_value
        self.enterContext(patch("app.database.external_message_exists", return_value=False))
        self.enterContext(patch("app.crypto.decrypt", return_value="mock-password"))
        self.imap.select.return_value = ("OK", [b"11"])
        self.imap.response.return_value = ("UIDVALIDITY", [b"42"])
        self.imap.search.return_value = ("OK", [b"11"])
        self.imap.fetch.side_effect = lambda seq, fields: (
            "OK", [(b"11 (UID 23 FLAGS () BODY[]", RAW)] if "BODY" in fields else [b"11 (UID 23 FLAGS ())"]
        )
        self.imap.capability.return_value = ("OK", [b"IMAP4rev1 MOVE UIDPLUS"])
        self.imap.list.return_value = ("OK", [b'(\\Trash) "/" "Deleted Items"'])
        self.pop.uidl.return_value = (b"+OK", [b"2 abc"], 5)
        self.pop.retr.return_value = (b"+OK", RAW.splitlines(), len(RAW))

    def adapter(self, policy="permanent", protocol="imap", **overrides):
        config = dict(incoming_protocol=protocol, incoming_host="mail.example.test", incoming_port=993,
                      incoming_username="test", incoming_password="encrypted", incoming_mailbox="Team Inbox")
        if policy:
            config["mailbox_deletion_policy"] = policy
        config.update(overrides)
        return build_adapter(dict(id=1, type="classic_email", name="Mail", config_json=json.dumps(config)))

    def reference(self, adapter):
        event, = adapter.poll()
        validate_email_received(event)
        return event["message"]["mailbox_ref"]

    def test_move_only_the_original_and_retry_after_missing_uid(self):
        adapter = self.adapter("trash")
        ref = self.reference(adapter)
        self.imap.uid.side_effect = [FETCH, ("OK", []), ("OK", [None])]
        adapter.delete_original(ref, "trash")
        adapter.delete_original(ref, "trash")
        self.imap.select.assert_called_with('"Team Inbox"')
        self.assertEqual([c for c in self.imap.uid.call_args_list if c.args[0] != "FETCH"],
                         [call("MOVE", "23", '"Deleted Items"')])

    def test_uid_expunge_only_and_propagate_failure(self):
        adapter = self.adapter()
        ref = self.reference(adapter)
        self.imap.uid.side_effect = [FETCH, ("OK", []), ("NO", [])]
        with self.assertRaises(RuntimeError):
            adapter.delete_original(ref, "permanent")
        self.assertEqual(self.imap.uid.call_args_list[1:],
                         [call("STORE", "23", "+FLAGS.SILENT", "(\\Deleted)"), call("EXPUNGE", "23")])
        self.imap.expunge.assert_not_called()
        self.imap.close.assert_not_called()

    def test_refuse_stale_identity_or_unsupported_actions(self):
        adapter = self.adapter()
        ref = self.reference(adapter)
        self.imap.uid.return_value = FETCH
        self.imap.capability.return_value = ("OK", [b"IMAP4rev1"])
        for changed in ({"uid": "1:*"}, {"uidvalidity": "43"}, {"folder": "Other"},
                        {"message_id": "<wrong@example.test>"}, {"uid": "24"}, {}):
            with self.subTest(changed=changed), self.assertRaises((RuntimeError, ValueError)):
                adapter.delete_original(ref | changed, "permanent")
        for current in (self.adapter(None), self.adapter("keep"), self.adapter("trash"),
                        self.adapter(incoming_username="different")):
            with self.assertRaises(ValueError):
                current.delete_original(ref, "permanent")
        self.assertTrue(all(c.args[0] == "FETCH" for c in self.imap.uid.call_args_list))

    def test_missing_uidvalidity_does_not_prevent_import(self):
        self.imap.untagged_responses = {"UIDNOTSTICKY": [b""]}
        self.assertNotIn("mailbox_ref", self.adapter().poll()[0]["message"])
        self.imap.untagged_responses = {}
        self.imap.response.return_value = ("UIDVALIDITY", [None])
        self.assertNotIn("mailbox_ref", self.adapter().poll()[0]["message"])

    def test_pop3_resolves_current_number_and_commits_once(self):
        adapter = self.adapter(protocol="pop3")
        ref = self.reference(adapter)
        self.pop.uidl.side_effect = [(b"+OK", [b"1 abc", b"2 xyz"], 10), (b"+OK", [b"1 xyz"], 5)]
        adapter.delete_original(ref, "permanent")
        adapter.delete_original(ref, "permanent")
        self.pop.dele.assert_called_once_with(1)
        self.assertEqual(self.pop.quit.call_count, 3)

    def test_pop3_refuses_trash_ambiguous_and_reused_uidl(self):
        adapter = self.adapter(protocol="pop3")
        ref = self.reference(adapter)
        with self.assertRaises(ValueError):
            self.adapter("trash", "pop3").delete_original(ref, "trash")
        self.pop.uidl.side_effect = [(b"+OK", [b"1 abc", b"2 abc"], 10), (b"+OK", [b"1 abc"], 5)]
        self.pop.retr.return_value = (b"+OK", [b"Message-ID: <wrong@example.test>"], 33)
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                adapter.delete_original(ref, "permanent")
        self.pop.dele.assert_not_called()

    def test_connection_form_defaults_and_saved_policy(self):
        env = Environment(loader=FileSystemLoader(ROOT / "KoreUI" / "KoreComms" / "templates"))
        template = env.get_template("connection_edit.html")
        for kind in ("classic_email", "gmail"):
            for iface, config, expected in (
                (None, {"mailbox_deletion_policy": "permanent"}, "keep"),
                ({"id": 1}, {}, "keep"),
                ({"id": 1}, {"mailbox_deletion_policy": "trash"}, "trash"),
            ):
                page = template.render(iface_type=kind, iface=iface, config=config,
                                       request={"url": {"path": "/connections"}})
                self.assertIn(f'value="{expected}" selected', page)
                self.assertIn("cannot be undone", page)
                if kind == "gmail":
                    self.assertIn("requires Gmail reauthorisation", page)
