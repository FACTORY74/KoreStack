"""Identify inbound mail at receipt and recheck that identity before cleanup."""
from __future__ import annotations

import email
import hashlib
import imaplib
import json
import poplib
import re
import ssl
from contextlib import suppress
from email.message import Message


def _account(connection_id: int, cfg: dict) -> str:
    identity = [connection_id, cfg["incoming_protocol"], cfg["incoming_host"],
                int(cfg["incoming_port"]), cfg["incoming_username"]]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _message_id(message: Message) -> str | None:
    ids = message.get_all("Message-ID", [])
    if len(ids) == 1 and re.fullmatch(r"<[^<>\s]+>", ids[0].strip()):
        return ids[0].strip()
    return None


def attach_ref(event: dict, cfg: dict, message: Message, **locator: str) -> None:
    message_id = _message_id(message)
    if message_id and cfg.get("incoming_protocol") in ("imap", "pop3"):
        event["message"]["mailbox_ref"] = {
            "account": _account(event["source"]["connection_id"], cfg),
            "protocol": cfg["incoming_protocol"], "message_id": message_id, **locator,
        }


def quoted(folder: str) -> str:
    if not folder or any(c in folder for c in "\r\n\0"):
        raise ValueError("Invalid IMAP mailbox")
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _valid_uid(value: str) -> bool:
    return bool(isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,9}", value)
                and int(value) <= 4294967295)


def uidvalidity(client: imaplib.IMAP4) -> str | None:
    if "UIDNOTSTICKY" in client.untagged_responses:
        return None
    response = client.response("UIDVALIDITY")
    if response and response[0] == "UIDVALIDITY" and len(response[1]) == 1:
        raw = response[1][0]
        if isinstance(raw, bytes) and raw.isdigit() and _valid_uid(raw.decode()):
            return raw.decode()
    return None


def fetch_uid(parts: list) -> str | None:
    # Servers can place the UID after the body literal, not just before it.
    metadata = parts[0][0] if isinstance(parts[0], tuple) else parts[0]
    if isinstance(metadata, str):
        metadata = metadata.encode()
    if len(parts) > 1 and isinstance(parts[1], bytes) and parts[1].startswith(b" "):
        metadata += parts[1]
    matches = re.findall(rb"\bUID ([0-9]+)\b", metadata, re.I)
    if len(matches) == 1 and _valid_uid(matches[0].decode()):
        return matches[0].decode()
    return None


def _ok(response: tuple) -> list:
    status, data = response
    if status != "OK":
        raise RuntimeError("IMAP mailbox cleanup command failed")
    return data


def _trash_folder(client: imaplib.IMAP4, source: str) -> str:
    folders = []
    for row in _ok(client.list()):
        if not isinstance(row, bytes):
            continue
        match = re.fullmatch(rb'\(([^)]*)\) (?:NIL|"(?:\\.|[^"\\])*") (.+)', row)
        if not match or b"\\trash" not in match[1].lower().split():
            continue
        folder = match[2].decode("ascii")
        if folder.startswith('"') and folder.endswith('"'):
            folder = re.sub(r'\\(["\\])', r'\1', folder[1:-1])
        folders.append(folder)
    if len(folders) != 1 or folders[0].casefold() == source.casefold():
        raise RuntimeError("A unique, distinct IMAP Trash folder is required")
    return quoted(folders[0])


def _delete_imap(cfg: dict, ref: dict, policy: str) -> None:
    uid = ref.get("uid")
    folder = cfg.get("incoming_mailbox") or "INBOX"
    if not _valid_uid(uid) or not _valid_uid(ref.get("uidvalidity")) or ref.get("folder") != folder:
        raise ValueError("Missing or changed IMAP mailbox identity")
    client = imaplib.IMAP4_SSL(cfg["incoming_host"], int(cfg["incoming_port"]),
                               ssl_context=ssl.create_default_context(), timeout=30)
    try:
        client.login(cfg["incoming_username"], cfg["incoming_password"])
        _ok(client.select(quoted(folder)))
        if uidvalidity(client) != ref["uidvalidity"]:
            raise RuntimeError("IMAP UIDVALIDITY changed")
        parts = _ok(client.uid("FETCH", uid, "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])"))
        if parts == [None]:
            return  # Already moved or removed, including after a lost response.
        if not parts or not isinstance(parts[0], tuple) or any(isinstance(p, tuple) for p in parts[1:]):
            raise RuntimeError("Cannot verify original IMAP message")
        if (fetch_uid(parts) != uid
                or _message_id(email.message_from_bytes(parts[0][1])) != ref["message_id"]):
            raise RuntimeError("Original IMAP message identity mismatch")
        caps = b" ".join(_ok(client.capability())).upper().split()
        if policy == "trash":
            if b"MOVE" not in caps:
                raise RuntimeError("IMAP MOVE required to move to Trash")
            _ok(client.uid("MOVE", uid, _trash_folder(client, folder)))
        else:
            if b"UIDPLUS" not in caps:
                raise RuntimeError("IMAP UIDPLUS required for targeted expunge")
            _ok(client.uid("STORE", uid, "+FLAGS.SILENT", "(\\Deleted)"))
            _ok(client.uid("EXPUNGE", uid))
    finally:
        # CLOSE and bare EXPUNGE also purge unrelated messages marked \Deleted.
        with suppress(Exception):
            client.logout()


def _delete_pop3(cfg: dict, ref: dict) -> None:
    if not re.fullmatch(r"[!-~]{1,70}", ref.get("uidl") or ""):
        raise ValueError("Missing POP3 UIDL")
    client = poplib.POP3_SSL(cfg["incoming_host"], int(cfg["incoming_port"]),
                             context=ssl.create_default_context(), timeout=30)
    try:
        client.user(cfg["incoming_username"])
        client.pass_(cfg["incoming_password"])
        numbers = []
        for line in client.uidl()[1]:
            number, uidl = line.split()
            if uidl == ref["uidl"].encode():
                numbers.append(int(number))
        if len(numbers) > 1:
            raise RuntimeError("Ambiguous POP3 UIDL")
        if numbers:
            number = numbers[0]
            message = email.message_from_bytes(b"\r\n".join(client.retr(number)[1]))
            if _message_id(message) != ref["message_id"]:
                raise RuntimeError("Original POP3 message identity mismatch")
            client.dele(number)
        client.quit()  # Only QUIT commits DELE; a failed commit must be retried.
    finally:
        with suppress(Exception):
            client.close()


def delete_original(connection_id: int, cfg: dict, ref: dict, policy: str) -> None:
    if policy not in ("trash", "permanent") or policy != cfg.get("mailbox_deletion_policy", "keep"):
        raise ValueError("Mailbox deletion is disabled or policy changed")
    if (not isinstance(ref, dict) or not ref.get("message_id")
            or ref.get("protocol") != cfg.get("incoming_protocol")
            or ref.get("account") != _account(connection_id, cfg)):
        raise ValueError("Missing or changed original mailbox identity")
    if ref["protocol"] == "imap":
        _delete_imap(cfg, ref, policy)
    elif ref["protocol"] == "pop3" and policy == "permanent":
        _delete_pop3(cfg, ref)
    else:
        raise ValueError("Mailbox policy unsupported by this protocol")
