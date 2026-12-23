# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Gmail interface adapter for KoreComms.
#
# Authentication:
#   OAuth2 with a stored refresh token.  The refresh token and client credentials are
#   stored encrypted in interfaces.config_json under the keys 'client_id', 'client_secret',
#   and 'refresh_token'.
#
# Polling:
#   Uses the Gmail "after:" search operator anchored to the timestamp of the last successful
#   poll (stored as 'last_poll_epoch' in config_json).  Messages are de-duplicated via their
#   Gmail message ID stored in external_messages.external_message_id.
#
# Related modules:
#   - app/interfaces/common/base.py     -- BaseInterface ABC
#   - app/interfaces/common/registry.py -- registered as type "gmail"
#   - app/interfaces/gmail/oauth.py     -- OAuth helpers for the WebUI authorization flow
#   - app/crypto.py                     -- encrypt/decrypt OAuth credentials
#   - app/database.py                   -- conversation routing and dedup records
# MARK: FUNCTIONS
# Primary types: GmailInterface.
# Function inventory:
# - _decrypt_config: Implements the  decrypt config operation for this module.
# - _build_service: Implements the  build service operation for this module.
# - _extract_body: Implements the  extract body operation for this module.
# - _header_value: Implements the  header value operation for this module.
# - poll: Implements the poll operation for this module.
# - route_reply: Implements the route reply operation for this module.
# - send_new: Implements the send new operation for this module.
# ====================================================================================================
from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import time
from email.utils import getaddresses, parseaddr

import google.auth.transport.requests
import google.oauth2.credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from app import crypto, database as db
from app.email_contract import build_email_received_event, build_email_send_command
from app.email_processing import email_content_type, html_email_text, outgoing_message, reply_headers
from app.interfaces.common.base import BaseInterface
from app.interfaces.gmail.oauth import scopes_for

logger = logging.getLogger(__name__)

_SECRET_KEYS = ("client_id", "client_secret", "refresh_token")
_MESSAGE_ID_RE = re.compile(r"<[^>]+>")


class GmailInterface(BaseInterface):

    def _decrypt_config(self) -> dict:
        """Return config dict with secret values decrypted."""
        raw = json.loads(self.config.get("config_json", "{}"))
        result = {}
        for k, v in raw.items():
            if k in _SECRET_KEYS and v:
                try:
                    result[k] = crypto.decrypt(v)
                except Exception:
                    result[k] = v
            else:
                result[k] = v
        return result

    def _build_service(self):
        cfg = self._decrypt_config()
        creds = google.oauth2.credentials.Credentials(
            token=None,
            refresh_token=cfg.get("refresh_token"),
            token_uri="https://oauth2.googleapis.com/token",
            client_id=cfg.get("client_id"),
            client_secret=cfg.get("client_secret"),
            scopes=scopes_for(cfg.get("gmail_authorized_policy", "keep")),
        )
        request = google.auth.transport.requests.Request()
        creds.refresh(request)
        return build("gmail", "v1", credentials=creds, cache_discovery=False)

    @staticmethod
    def _extract_body(payload: dict, wanted: str = "text/plain") -> str:
        if payload.get("filename"):
            return ""
        mime_type = payload.get("mimeType", "")
        if mime_type == wanted:
            data = payload.get("body", {}).get("data", "")
            text = base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
            return html_email_text(text) if wanted == "text/html" else text
        if "parts" in payload:
            for part in payload["parts"]:
                text = GmailInterface._extract_body(part, wanted)
                if text:
                    return text
        return ""

    @staticmethod
    def _header_value(headers: list[dict], name: str) -> str:
        name_lower = name.lower()
        for h in headers:
            if h.get("name", "").lower() == name_lower:
                return h.get("value", "")
        return ""

    @staticmethod
    def _account_key(service) -> str:
        profile = service.users().getProfile(userId="me").execute()
        address = profile.get("emailAddress")
        if not isinstance(address, str) or not address.strip():
            raise RuntimeError("Cannot verify Gmail account")
        return hashlib.sha256(address.strip().casefold().encode()).hexdigest()

    def delete_original(self, mailbox_ref: dict, policy: str) -> None:
        config = self._decrypt_config()
        if (policy not in {"trash", "permanent"} or config.get("mailbox_deletion_policy") != policy
                or config.get("gmail_authorized_policy") != policy):
            raise RuntimeError("Re-authorise Gmail for the selected mailbox policy")
        service = self._build_service()
        if self._account_key(service) != mailbox_ref.get("account") or not mailbox_ref.get("gmail_id"):
            raise ValueError("Gmail message or account identity mismatch")
        messages = service.users().messages()
        action = messages.trash if policy == "trash" else messages.delete
        try:
            action(userId="me", id=mailbox_ref["gmail_id"]).execute()
        except HttpError as exc:
            if exc.resp.status != 404:
                raise

    def poll(self) -> list[dict]:
        self._poll_epoch = None
        started = int(time.time())
        cfg = self._decrypt_config()
        if not cfg.get("refresh_token"):
            logger.warning("Gmail interface %d: no refresh token — skipping poll", self.interface_id)
            return []

        last_epoch = int(cfg.get("last_poll_epoch", 0))
        after = max(0, last_epoch - 30)
        query = f"is:unread after:{after}" if after else "is:unread"

        try:
            service = self._build_service()
            result = service.users().messages().list(
                userId="me", q=query, maxResults=100
            ).execute()
        except HttpError as exc:
            logger.error("Gmail poll failed for interface %d: %s", self.interface_id, exc)
            return []

        refs = result.get("messages", [])
        while token := result.get("nextPageToken"):
            result = service.users().messages().list(userId="me", q=query, maxResults=100, pageToken=token).execute()
            refs.extend(result.get("messages", []))
        messages: list[dict] = []
        received = {}
        complete = True
        account = None
        for ref in reversed(refs):
            gm_id = ref["id"]
            if db.external_message_exists(gm_id):
                continue
            if account is None:
                account = self._account_key(service)
            try:
                gm_msg = service.users().messages().get(
                    userId="me", id=gm_id, format="full"
                ).execute()
            except HttpError as exc:
                logger.error("Gmail get message %s failed: %s", gm_id, exc)
                complete = False
                continue

            headers = gm_msg.get("payload", {}).get("headers", [])
            subject = self._header_value(headers, "Subject") or "(no subject)"
            from_header = self._header_value(headers, "From")
            reply_to = self._header_value(headers, "Reply-To") or None
            sender = reply_to if reply_to and parseaddr(reply_to)[1] else from_header
            thread_id = gm_msg.get("threadId", gm_id)
            body = self._extract_body(gm_msg.get("payload", {}))
            content_type = "text/plain"
            if not body.strip():
                body = self._extract_body(gm_msg.get("payload", {}), "text/html")
                content_type = "text/html"
            received[gm_id] = int(gm_msg.get("internalDate") or 0)
            header_values = {
                name: self._header_value(headers, name) or None
                for name in ("Message-ID", "In-Reply-To", "References", "Date")
            }
            references = _MESSAGE_ID_RE.findall(
                f"{header_values['References'] or ''} {header_values['In-Reply-To'] or ''}"
            )
            messages.append(build_email_received_event(
                connection_id=self.interface_id,
                connection_name=self.name,
                connection_type="gmail",
                message={
                    "external_message_id": gm_id,
                    "mailbox_ref": {"gmail_id": gm_id, "account": account},
                    "external_thread_id": thread_id,
                    "reply_references": references,
                    "sender": sender,
                    "from": from_header,
                    "reply_to": reply_to,
                    "to": [address for _, address in getaddresses([self._header_value(headers, "To")]) if address],
                    "cc": [address for _, address in getaddresses([self._header_value(headers, "Cc")]) if address],
                    "subject": subject,
                    "content": body,
                    "content_type": content_type,
                    "headers": {
                        "message_id": header_values["Message-ID"],
                        "in_reply_to": header_values["In-Reply-To"],
                        "references": header_values["References"],
                        "date": header_values["Date"],
                    },
                },
            ))

        if complete:
            self._poll_epoch = started
        return sorted(messages, key=lambda event: received[event["message"]["external_message_id"]])

    def acknowledge_poll(self) -> None:
        if self._poll_epoch is None:
            return
        # A poll started before a policy edit must not restore the previous settings.
        with db.get_db() as conn:
            conn.execute(
                "UPDATE interfaces SET config_json=json_set(config_json,'$.last_poll_epoch',?) "
                "WHERE id=? AND config_json=?",
                (self._poll_epoch, self.interface_id, self.config.get("config_json", "{}")),
            )

    def route_reply(self, conversation_id: int, content: str) -> None:
        conv = db.conversation_get(conversation_id)
        last_msg = db.external_message_get_last_inbound(conversation_id)

        thread_id = conv["external_thread_id"] if conv else None
        to = last_msg["sender_display"] if last_msg else ""
        subject = (conv.get("korechat_id") or "") if conv else ""
        self._send_reply(to, subject, content, thread_id)

    def route_email_reply(self, conversation_id: int, content: str, parent: dict) -> None:
        anchor, references = reply_headers(parent)
        self._send_reply(parent["sender"], parent["subject"], content, parent["external_thread_id"], anchor, references)

    def _send_reply(self, to, subject, content, thread_id, anchor="", references="") -> None:

        command = build_email_send_command(
            recipient=to,
            subject=f"Re: {subject}" if not subject.lower().startswith("re:") else subject,
            content=content,
            content_type=email_content_type(content),
            thread_id=thread_id,
            in_reply_to=anchor or None,
        )
        message_data = command["message"]
        mime = outgoing_message(message_data)
        if anchor:
            mime["In-Reply-To"] = anchor
            mime["References"] = references
        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()

        body: dict = {"raw": raw}
        if message_data.get("thread_id"):
            body["threadId"] = message_data["thread_id"]

        try:
            service = self._build_service()
            service.users().messages().send(userId="me", body=body).execute()
        except HttpError as exc:
            raise RuntimeError(f"Gmail send failed: {exc}") from exc

    def send_new(self, recipient: str, subject: str, content: str) -> dict:
        command = build_email_send_command(
            recipient=recipient,
            subject=subject,
            content=content,
            content_type=email_content_type(content),
        )
        message_data = command["message"]
        mime = outgoing_message(message_data)
        raw = base64.urlsafe_b64encode(mime.as_bytes()).decode()

        try:
            service = self._build_service()
            sent = service.users().messages().send(
                userId="me", body={"raw": raw}
            ).execute()
        except HttpError as exc:
            raise RuntimeError(f"Gmail send_new failed: {exc}") from exc

        return {
            "external_thread_id": sent.get("threadId", sent.get("id")),
            "external_message_id": sent.get("id"),
        }