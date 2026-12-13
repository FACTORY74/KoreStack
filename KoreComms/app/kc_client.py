# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# HTTP client for the KoreChat service.
#
# Uses stdlib urllib only — no extra dependencies.
# Every public function raises RuntimeError on network/HTTP errors so the
# caller (typically the poller thread) can catch, log, and continue without crashing.
#
# Public API:
#   _base()    -- returns the configured KoreChat base URL
#   _post()    -- HTTP POST helper returning parsed JSON
#   _get()     -- HTTP GET helper returning parsed JSON
#   _patch()   -- HTTP PATCH helper returning parsed JSON
#
# Related modules:
#   - app/poller.py   -- calls kc_client to forward inbound messages and drain outbound queue
#   - app/server.py   -- calls kc_client to list conversations and send replies
# MARK: FUNCTIONS
# Function inventory:
# - _base: Implements the  base operation for this module.
# - _post: Implements the  post operation for this module.
# - _get: Implements the  get operation for this module.
# - _patch: Implements the  patch operation for this module.
# - _delete: Implements the  delete operation for this module.
# - find_conversation_by_external_id: Finds conversation by external id for this module.
# - create_conversation: Creates conversation for this module.
# - set_conversation_channel_type: Sets conversation channel type for this module.
# - find_or_create_conversation: Finds or create conversation for this module.
# - get_conversation: Returns conversation for this module.
# - get_conversation_detail: Returns conversation detail for this module.
# - delete_conversation: Deletes conversation for this module.
# - append_message: Appends message for this module.
# - has_internal_message_tag: Checks whether internal message tag is true.
# - get_messages: Returns messages for this module.
# - append_input_history: Appends input history for this module.
# - mark_message_sent: Marks message sent for this module.
# - claim_next_event: Claims next event for this module.
# - complete_event: Implements the complete event operation for this module.
# ====================================================================================================
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from app.config import cfg


_INTERNAL_MESSAGE_TAGS = frozenset({"slashcommand", "slashcommand_response"})
_ERROR_TAGS = frozenset({"agent_error", "agent_workflow_failed", "invalid_model_output"})

logger = logging.getLogger(__name__)

_CLAIMED_BY = "korecomms"


# ---------------------------------------------------------------------------
# Internal transport
# ---------------------------------------------------------------------------

def _base() -> str:
    return cfg["korechat_url"].rstrip("/")


def _post(path: str, payload: dict) -> dict:
    url  = f"{_base()}{path}"
    data = json.dumps(payload).encode()
    req  = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        raise RuntimeError(f"POST {path} → HTTP {exc.code}: {body}") from exc
    except OSError as exc:
        raise RuntimeError(f"POST {path} connection error: {exc}") from exc


def _get(path: str) -> tuple[int, bytes]:
    """Return (status_code, body_bytes). Raises RuntimeError on OS errors."""
    url = f"{_base()}{path}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()
        if exc.code in (204, 404):
            return exc.code, b""
        raise RuntimeError(
            f"GET {path} → HTTP {exc.code}: {body.decode(errors='replace')}"
        ) from exc
    except OSError as exc:
        raise RuntimeError(f"GET {path} connection error: {exc}") from exc


def _patch(path: str, payload: dict) -> dict:
    url  = f"{_base()}{path}"
    data = json.dumps(payload).encode()
    req  = urllib.request.Request(
        url, data=data, method="PATCH",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        raise RuntimeError(f"PATCH {path} → HTTP {exc.code}: {body}") from exc
    except OSError as exc:
        raise RuntimeError(f"PATCH {path} connection error: {exc}") from exc


def _delete(path: str) -> None:
    url = f"{_base()}{path}"
    req = urllib.request.Request(
        url, method="DELETE", headers={"Accept": "application/json"}
    )
    try:
        urllib.request.urlopen(req, timeout=10).close()
    except urllib.error.HTTPError as exc:
        if exc.code not in (200, 204, 404):
            body = exc.read().decode(errors="replace")
            raise RuntimeError(f"DELETE {path} → HTTP {exc.code}: {body}") from exc
    except OSError as exc:
        raise RuntimeError(f"DELETE {path} connection error: {exc}") from exc


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------

def find_conversation_by_external_id(external_id: str) -> dict | None:
    """Return an existing KC conversation by external_id, or None."""
    encoded = urllib.parse.quote(external_id, safe="")
    status_code, body = _get(f"/conversations/by-external-id/{encoded}")
    if status_code == 404 or not body:
        return None
    return json.loads(body)


def create_conversation(
    external_id:  str,
    channel_type: str = "email",
    subject:      str | None = None,
) -> dict:
    """Create a new KC conversation. Returns the full conversation record."""
    return _post("/conversations", {
        "channel_type": channel_type,
        "subject":      subject,
        "external_id":  external_id,
    })


def set_conversation_channel_type(kc_conversation_id: int, channel_type: str) -> dict:
    """Set the delivery channel on an existing KoreChat conversation."""
    return _patch(
        f"/conversations/{kc_conversation_id}",
        {"channel_type": channel_type},
    )


def find_or_create_conversation(
    external_id:  str,
    channel_type: str = "email",
    subject:      str | None = None,
) -> dict:
    """Return the KC conversation matching external_id, creating it if absent."""
    existing = find_conversation_by_external_id(external_id)
    if existing is not None:
        return existing
    return create_conversation(external_id, channel_type, subject)


def get_conversation(kc_conversation_id: int) -> dict | None:
    """Return the full KC conversation record (includes unsummarised messages)."""
    status_code, body = _get(f"/conversations/{kc_conversation_id}")
    if status_code == 404 or not body:
        return None
    return json.loads(body)


def get_conversation_detail(kc_conversation_id: int) -> dict | None:
    """Return conversation, messages, and events in one KC round-trip."""
    status_code, body = _get(f"/conversations/{kc_conversation_id}/detail")
    if status_code == 404 or not body:
        return None
    return json.loads(body)


def delete_conversation(kc_conversation_id: int) -> None:
    _delete(f"/conversations/{kc_conversation_id}")


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------

def append_message(
    kc_conversation_id: int,
    direction:          str,
    content:            str,
    sender_display:     str = "",
    status:             str = "received",
    delivery_eligible:  bool = True,
    tags:               list[str] | None = None,
    metadata:           dict | None = None,
    response_payload:   dict | None = None,
) -> dict:
    """Append a message to a KC conversation. Returns the new message record."""
    return _post(
        f"/conversations/{kc_conversation_id}/messages",
        {
            "direction":      direction,
            "content":        content,
            "sender_display": sender_display,
            "status":         status,
            "delivery_eligible": delivery_eligible,
            "tags":           tags or [],
            "metadata":       metadata,
            "response_payload": response_payload,
        },
    )


def has_internal_message_tag(message: dict, *, include_errors: bool = True) -> bool:
    """Exclude errors from delivery but allow them in the operator transcript."""
    tags = message.get("tags") or []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except json.JSONDecodeError:
            tags = []
    if not isinstance(tags, list):
        return False
    excluded = _INTERNAL_MESSAGE_TAGS | _ERROR_TAGS if include_errors else _INTERNAL_MESSAGE_TAGS
    return any(str(tag).strip() in excluded for tag in tags)


def get_messages(
    kc_conversation_id: int,
    direction:          str | None = None,
    *,
    status: str | None = None,
) -> list[dict]:
    """Page drafts by ID so changes to earlier messages cannot shift the cursor."""
    params = {k: v for k, v in {"direction": direction, "status": status}.items() if v}
    messages = []
    while True:
        qs = urllib.parse.urlencode(params)
        code, body = _get(f"/conversations/{kc_conversation_id}/messages?{qs}")
        if code == 404 or not body:
            return messages
        page = json.loads(body)
        messages.extend(page)
        if len(page) < 200:
            return messages
        params["after_id"] = str(page[-1]["id"])


def append_input_history(kc_conversation_id: int, text: str) -> list[str]:
    """Append a prompt to KC input history and return the updated entries."""
    payload = _patch(f"/conversations/{kc_conversation_id}/input-history", {"text": text})
    entries = payload.get("entries", [])
    return entries if isinstance(entries, list) else []


def mark_message_sent(kc_message_id: int) -> None:
    """Mark a KC message status as 'sent'."""
    _patch(f"/messages/{kc_message_id}", {"status": "sent"})


def mark_message_suppressed(kc_message_id: int) -> None:
    _patch(f"/messages/{kc_message_id}", {"status": "suppressed"})


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

def claim_next_event() -> dict | None:
    """Atomically claim the next pending event addressed to KoreComms.

    Returns a dict with ``id``, ``event_type``, ``conversation_id`` and
    (populated by KC) ``conversation`` with its unsummarised messages.
    Returns None when the queue is empty (HTTP 204).

    NOTE: KC's /events/next does not filter by event_type. KoreComms
    should inspect the returned event_type and complete with status='failed'
    if it receives an event it cannot handle (e.g. 'response_needed' which
    belongs to KoreAgent). This is a known gap to address in KC when an
    event_type filter parameter is added to /events/next.
    """
    status_code, body = _get(f"/events/next?claimed_by={_CLAIMED_BY}")
    if status_code == 204 or not body:
        return None
    return json.loads(body)


def complete_event(event_id: int, status: str = "completed") -> None:
    _post(f"/events/{event_id}/complete", {"status": status})
