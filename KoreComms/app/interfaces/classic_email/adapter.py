# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# adapter module. This file groups related implementation behind a focused module boundary;
# callers use its types and functions instead of duplicating its local policy or mechanics.
# MARK: FUNCTIONS
# Primary types: ClassicEmailInterface.
# Function inventory:
# - _config: Implements the  config operation for this module.
# - _text: Implements the  text operation for this module.
# - _html_to_text: Implements the  html to text operation for this module.
# - _body: Implements the  body operation for this module.
# - _reply_sender: Resolves the reply address (Reply-To, falling back to From).
# - _message_data: Implements the  message data operation for this module.
# - _is_self_sent: Implements the  is self sent operation for this module.
# - _imap_messages: Implements the  imap messages operation for this module.
# - _pop3_messages: Implements the  pop3 messages operation for this module.
# - poll: Implements the poll operation for this module.
# - _send: Implements the  send operation for this module.
# - route_reply: Implements the route reply operation for this module.
# - send_new: Implements the send new operation for this module.
# ====================================================================================================

"""Classic email adapter using IMAP or POP3 for inbound mail and SMTP for delivery."""
from __future__ import annotations

import email
import imaplib
import json
import logging
import poplib
import re
import smtplib
import ssl
import time
from collections import Counter
from email.header import decode_header, make_header
from email.message import Message
from email.utils import getaddresses, make_msgid, parseaddr

from app import crypto, database as db
from app.email_contract import build_email_received_event, build_email_send_command
from app.email_processing import email_content_type, html_email_text, outgoing_message, reply_headers
from app.interfaces.common.base import BaseInterface
from app.interfaces.classic_email import mailbox

logger = logging.getLogger(__name__)

_SECRET_KEYS = ("incoming_password", "outgoing_password")
_MESSAGE_ID_RE = re.compile(r"<[^>]+>")


class ClassicEmailInterface(BaseInterface):
    """Bridge a standards-based mailbox into KoreComms."""

    def _config(self) -> dict:
        raw = json.loads(self.config.get("config_json", "{}"))
        result = {}
        for key, value in raw.items():
            if key in _SECRET_KEYS and value:
                try:
                    result[key] = crypto.decrypt(value)
                except Exception:
                    result[key] = value
            else:
                result[key] = value
        return result

    @staticmethod
    def _text(value: str | None) -> str:
        if not value:
            return ""
        return str(make_header(decode_header(value)))

    @classmethod
    def _body_with_type(cls, message: Message) -> tuple[str, str]:
        if message.is_multipart():
            for part in message.walk():
                if part.get_content_type() == "text/plain" and not part.get_filename():
                    return cls._body_with_type(part)
            for part in message.walk():
                if part.get_content_type() == "text/html" and not part.get_filename():
                    return cls._body_with_type(part)
            return "", "text/plain"
        payload = message.get_payload(decode=True) or b""
        content = payload.decode(message.get_content_charset() or "utf-8", errors="replace").strip()
        content_type = message.get_content_type()
        return (html_email_text(content) if content_type == "text/html" else content), content_type

    @classmethod
    def _body(cls, message: Message) -> str:
        return cls._body_with_type(message)[0]

    @classmethod
    def _reply_sender(cls, message: Message) -> str:
        """Return the address replies should go to: Reply-To when it holds an address, otherwise From."""
        reply_to = cls._text(message.get("Reply-To"))
        if parseaddr(reply_to)[1]:
            return reply_to
        return cls._text(message.get("From"))

    @staticmethod
    def _addresses(value: str) -> list[str]:
        return [address for _, address in getaddresses([value]) if address]

    def _message_data(self, message_id: str, raw: bytes) -> dict:
        email_message = email.message_from_bytes(raw)
        sender = self._reply_sender(email_message)
        references = []
        for header_name in ("References", "In-Reply-To"):
            references.extend(_MESSAGE_ID_RE.findall(email_message.get(header_name, "")))
        # The oldest referenced message identifies the email thread.  A reply
        # may list several IDs; retain them all for newsletter delivery lookup.
        message_header_id = email_message.get("Message-ID")
        external_thread_id = references[0] if references else (message_header_id or message_id)
        content, content_type = self._body_with_type(email_message)
        decoded_headers = {
            name: self._text(email_message.get(name)) if email_message.get(name) else None
            for name in ("Message-ID", "In-Reply-To", "References", "Date")
        }
        return build_email_received_event(
            connection_id=self.interface_id,
            connection_name=self.name,
            connection_type="classic_email",
            message={
                "external_message_id": message_id,
                "external_thread_id": external_thread_id,
                "reply_references": references,
                "sender": sender,
                "from": self._text(email_message.get("From")),
                "reply_to": self._text(email_message.get("Reply-To")) or None,
                "to": self._addresses(self._text(email_message.get("To"))),
                "cc": self._addresses(self._text(email_message.get("Cc"))),
                "subject": self._text(email_message.get("Subject")) or "(no subject)",
                "content": content,
                "content_type": content_type,
                "headers": {
                    "message_id": decoded_headers["Message-ID"],
                    "in_reply_to": decoded_headers["In-Reply-To"],
                    "references": decoded_headers["References"],
                    "date": decoded_headers["Date"],
                },
            },
        )

    @classmethod
    def _is_self_sent(cls, message: Message, cfg: dict) -> bool:
        """Ignore mail emitted by this connection to prevent mailbox feedback loops.

        Mail sent from our own address on behalf of someone else (e.g. a website
        form with Reply-To set to the visitor) is not self-sent.
        """
        if message.get("X-KoreComms-Auto-Reply") == "1":
            return True
        sender = parseaddr(cls._reply_sender(message))[1].casefold()
        own_addresses = {
            str(cfg.get(key) or "").strip().casefold()
            for key in ("incoming_username", "outgoing_username", "outgoing_from")
        }
        own_addresses.discard("")
        return bool(sender and sender in own_addresses)

    def _imap_messages(self, cfg: dict) -> list[dict]:
        client = imaplib.IMAP4_SSL(cfg["incoming_host"], int(cfg["incoming_port"]))
        try:
            client.login(cfg["incoming_username"], cfg["incoming_password"])
            folder = cfg.get("incoming_mailbox") or "INBOX"
            client.select(mailbox.quoted(folder))
            validity = mailbox.uidvalidity(client)
            search = (
                "OR UNSEEN SINCE " + time.strftime("%d-%b-%Y", time.localtime(time.time() - 86400))
                if cfg.get("import_recent_read")
                else "UNSEEN"
            )
            status, message_ids = client.search(None, search)
            if status != "OK":
                raise RuntimeError("IMAP unread-message search failed")
            messages: list[dict] = []
            cutoff = time.time() - 86400
            for sequence_id in message_ids[0].split():
                status, parts = client.fetch(sequence_id, "(UID FLAGS INTERNALDATE)")
                if status != "OK" or not parts or not isinstance(parts[0], bytes):
                    continue
                metadata = parts[0]
                if cfg.get("import_recent_read") and b"\\Seen" in metadata:
                    internal_date = imaplib.Internaldate2tuple(metadata)
                    if internal_date is None or time.mktime(internal_date) < cutoff:
                        continue
                uid = mailbox.fetch_uid(parts)
                if not uid:
                    raise RuntimeError("IMAP response missing message UID")
                message_id = f"imap:{self.interface_id}:{uid}"
                if db.external_message_exists(message_id):
                    if b"\\Seen" not in metadata and not db.external_message_removed(message_id):
                        result, _ = client.uid("STORE", uid, "+FLAGS.SILENT", "(\\Seen)")
                        if result != "OK":
                            logger.warning("Could not mark imported IMAP message %s read", message_id)
                    continue
                status, parts = client.fetch(sequence_id, "(UID BODY.PEEK[])")
                if status != "OK" or not parts or not isinstance(parts[0], tuple) or mailbox.fetch_uid(parts) != uid:
                    logger.warning("IMAP message changed before import; retrying next poll")
                    continue
                message = email.message_from_bytes(parts[0][1])
                if self._is_self_sent(message, cfg):
                    logger.info("Ignoring self-sent IMAP message %s", message_id)
                    continue
                event = self._message_data(message_id, parts[0][1])
                if validity:
                    mailbox.attach_ref(event, cfg, message, folder=folder, uid=uid, uidvalidity=validity)
                messages.append(event)
            return messages
        finally:
            try:
                client.logout()
            except Exception:
                pass

    def _pop3_messages(self, cfg: dict) -> list[dict]:
        client = poplib.POP3_SSL(cfg["incoming_host"], int(cfg["incoming_port"]))
        try:
            client.user(cfg["incoming_username"])
            client.pass_(cfg["incoming_password"])
            messages: list[dict] = []
            entries = [item.split() for item in client.uidl()[1]]
            counts = Counter(uid for _, uid in entries)
            for number, uid in entries:
                message_id = f"pop3:{self.interface_id}:{uid.decode()}"
                if db.external_message_exists(message_id):
                    continue
                raw = b"\n".join(client.retr(int(number))[1]) + b"\n"
                message = email.message_from_bytes(raw)
                if self._is_self_sent(message, cfg):
                    logger.info("Ignoring self-sent POP3 message %s", message_id)
                    continue
                event = self._message_data(message_id, raw)
                if counts[uid] == 1:
                    mailbox.attach_ref(event, cfg, message, uidl=uid.decode())
                messages.append(event)
            return messages
        finally:
            try:
                client.quit()
            except Exception:
                pass

    def delete_original(self, mailbox_ref: dict, policy: str) -> None:
        """Apply the queued action only if it still matches this connection."""
        mailbox.delete_original(self.interface_id, self._config(), mailbox_ref, policy)

    def poll(self) -> list[dict]:
        cfg = self._config()
        required = ("incoming_host", "incoming_port", "incoming_username", "incoming_password")
        if not all(cfg.get(key) for key in required):
            logger.warning("Classic email interface %d is missing incoming settings", self.interface_id)
            return []
        try:
            return self._imap_messages(cfg) if cfg.get("incoming_protocol") == "imap" else self._pop3_messages(cfg)
        except (imaplib.IMAP4.error, OSError, poplib.error_proto) as exc:
            logger.error("Classic email poll failed for interface %d: %s", self.interface_id, exc)
            return []

    def _send(self, recipient: str, subject: str, content: str, *, in_reply_to: str = "", references: str = "") -> str:
        command = build_email_send_command(
            recipient=recipient,
            subject=subject,
            content=content,
            content_type=email_content_type(content),
            in_reply_to=in_reply_to or None,
        )
        message_data = command["message"]
        cfg = self._config()
        required = ("outgoing_host", "outgoing_port", "outgoing_username", "outgoing_password")
        if not all(cfg.get(key) for key in required):
            raise RuntimeError("Classic email interface is missing SMTP settings")
        message = outgoing_message(message_data)
        message["Message-ID"] = make_msgid()
        message["From"] = cfg.get("outgoing_from") or cfg["outgoing_username"]
        message["X-KoreComms-Auto-Reply"] = "1"
        if message_data.get("in_reply_to"):
            message["In-Reply-To"] = message_data["in_reply_to"]
            message["References"] = references or message_data["in_reply_to"]
        context = ssl.create_default_context()
        if cfg.get("outgoing_security") == "ssl":
            client = smtplib.SMTP_SSL(cfg["outgoing_host"], int(cfg["outgoing_port"]), context=context, timeout=30)
        else:
            client = smtplib.SMTP(cfg["outgoing_host"], int(cfg["outgoing_port"]), timeout=30)
        try:
            client.ehlo()
            if cfg.get("outgoing_security") == "starttls":
                client.starttls(context=context)
                client.ehlo()
            client.login(cfg["outgoing_username"], cfg["outgoing_password"])
            client.send_message(message)
        finally:
            client.quit()
        return message["Message-ID"] or "smtp:sent"

    def route_email_reply(self, conversation_id: int, content: str, parent: dict) -> list[dict]:
        recipient = parseaddr(parent["sender"])[1] or parent["sender"]
        subject = parent["subject"]
        anchor, references = reply_headers(parent)
        message_id = self._send(
            recipient, subject if subject.lower().startswith("re:") else f"Re: {subject}", content,
            in_reply_to=anchor or db.email_reply_anchor(conversation_id) or parent["external_thread_id"],
            references=references,
        )
        return [{"recipient": recipient, "message_id": message_id}]

    def route_reply(self, conversation_id: int, content: str) -> list[dict]:
        conv = db.conversation_get(conversation_id)
        inbound = db.external_message_get_last_inbound(conversation_id)
        if conv is None:
            raise RuntimeError(f"Conversation {conversation_id} not found")
        if conv.get("delivery_list_id"):
            recipients = db.distribution_list_members(int(conv["delivery_list_id"]))
            if not recipients:
                raise RuntimeError("Delivery list has no recipients")
            return [
                {
                    "recipient":  recipient["email"],
                    "message_id": self._send(recipient["email"], conv.get("delivery_subject") or "KoreComms report", content),
                }
                for recipient in recipients
            ]
        if conv.get("delivery_recipient"):
            recipient = conv["delivery_recipient"]
            return [{
                "recipient":  recipient,
                "message_id": self._send(recipient, conv.get("delivery_subject") or "KoreComms report", content),
            }]
        if inbound is None:
            raise RuntimeError("Classic email reply has no inbound message to address")
        recipient = parseaddr(inbound["sender_display"])[1] or inbound["sender_display"]
        subject = conv.get("korechat_id") or "(no subject)"
        message_id = self._send(
            recipient,
            subject if subject.lower().startswith("re:") else f"Re: {subject}",
            content,
            in_reply_to=db.email_reply_anchor(conversation_id) or conv.get("external_thread_id") or "",
        )
        return [{"recipient": recipient, "message_id": message_id}]

    def send_new(self, recipient: str, subject: str, content: str) -> dict:
        message_id = self._send(recipient, subject, content)
        return {"external_thread_id": message_id, "external_message_id": message_id}
