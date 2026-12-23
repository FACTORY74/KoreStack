# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Background polling thread for KoreComms — bridges external interfaces to KoreChat.
#
# Two duties run on a shared interval:
#   _poll_inbound   -- calls poll() on each enabled interface adapter, forwards new
#                      messages to KoreChat, and stores thin routing records locally
#                      for deduplication and reply anchoring.
#   _poll_outbound  -- drains KoreChat's outbound_ready event queue, routing each
#                      agent response back through the correct external interface.
#
# Public API:
#   start()  -- launches the polling thread (call once at startup from server.py)
#   stop()   -- signals the thread to exit gracefully
#
# Related modules:
#   - app/kc_client.py             -- forwards messages to / polls events from KoreChat
#   - app/database.py              -- reads/writes routing and dedup records
#   - app/interfaces/              -- adapter .poll() and .route_reply() methods
# MARK: FUNCTIONS
# Function inventory:
# - get_poll_timing: Returns poll timing for this module.
# - reset_poll_timing: Implements the reset poll timing operation for this module.
# - _conversation_name_for: Implements the  conversation name for operation for this module.
# - _resolve_kc_conversation: Implements the  resolve kc conversation operation for this module.
# - _forward_message: Implements the  forward message operation for this module.
# - _poll_inbound: Implements the  poll inbound operation for this module.
# - _route_outbound_for_conversation: Implements the  route outbound for conversation operation for this module.
# - _route_outbound_event: Implements the  route outbound event operation for this module.
# - _drain_outbound_events: Implements the  drain outbound events operation for this module.
# - _poll_outbound_scheduled: Implements the  poll outbound scheduled operation for this module.
# - _run: Implements the  run operation for this module.
# - start: Starts this module's primary operation.
# - stop: Stops this module's primary operation.
# ====================================================================================================
from __future__ import annotations

import json
import logging
import math
import threading
import time
from email.utils import parseaddr

from app import database as db, kc_client
from app.config import cfg
from app.email_contract import validate_email_received
from app.email_processing import extract_latest_reply, is_reply_subject
from app.interfaces.common.registry import build_adapter
from app.interfaces.classic_email import ClassicEmailInterface
from app.interfaces.gmail import GmailInterface

logger = logging.getLogger(__name__)

_thread: threading.Thread | None = None
_stop_event = threading.Event()
_timing_lock = threading.Lock()
_next_receive_polls: dict[int, float] = {}
_next_send_polls: dict[int, float] = {}
_OUTBOUND_EVENT_POLL_SECS = float(cfg.get("event_poll_interval", 1.0))
_MISSING_KC_POLICY = str(cfg.get("missing_kc_conversation_policy", "recreate")).strip().lower()


def _record_newsletter_publication(local_conv: dict, iface_row: dict, content: str, deliveries: object) -> None:
    """Persist one newsletter body and per-recipient SMTP reply-routing rows."""
    if iface_row.get("type") != "classic_email":
        return
    if not (local_conv.get("delivery_recipient") or local_conv.get("delivery_list_id")):
        return
    if not isinstance(deliveries, list):
        return
    settings = json.loads(iface_row.get("config_json", "{}"))
    try:
        reply_window_days = int(settings.get("newsletter_reply_window_days", 7))
    except (TypeError, ValueError):
        reply_window_days = 7
    publication_id = db.email_publication_create(
        source_conversation_id = local_conv["id"],
        interface_id           = iface_row["id"],
        subject                = str(local_conv.get("delivery_subject") or local_conv.get("korechat_id") or "KoreComms report"),
        body                   = content,
        deliveries             = deliveries,
        reply_window_days      = reply_window_days,
    )
    if publication_id is not None:
        db.log_activity("newsletter_published", f"publication={publication_id} deliveries={len(deliveries)}")


def get_poll_timing() -> dict[int, dict[str, int | None]]:
    """Return remaining seconds until each configured interface poll is due."""
    now = time.monotonic()
    with _timing_lock:
        receive_polls = dict(_next_receive_polls)
        send_polls = dict(_next_send_polls)
    interface_ids = set(receive_polls) | set(send_polls)
    return {
        interface_id: {
            "receive": max(0, math.ceil(receive_polls[interface_id] - now)) if interface_id in receive_polls else None,
            "send":    max(0, math.ceil(send_polls[interface_id] - now))    if interface_id in send_polls else None,
        }
        for interface_id in interface_ids
    }


def reset_poll_timing(interface_id: int, receive_interval: int, send_interval: int) -> None:
    """Restart an interface's timing countdowns after its settings are saved."""
    now = time.monotonic()
    with _timing_lock:
        _next_receive_polls[interface_id] = now + max(1, receive_interval)
        _next_send_polls[interface_id]    = now + max(1, send_interval)


def _conversation_name_for(local_conv: dict) -> str:
    name = (local_conv.get("chat_name") or "").strip()
    if name:
        return name
    fallback = local_conv.get("external_thread_id") or f"kccomms:{local_conv['id']}"
    db.conversation_set_name(local_conv["id"], fallback)
    local_conv["chat_name"] = fallback
    return fallback


def _resolve_kc_conversation(local_conv: dict) -> dict | None:
    conversation_name = _conversation_name_for(local_conv)
    kc_conv = kc_client.find_conversation_by_external_id(conversation_name)
    linked_id = local_conv.get("kc_chat_id")
    if linked_id is not None and (kc_conv or {}).get("id") != linked_id:
        # Keep the original identity until the durable deletion event arrives.
        return None
    if kc_conv is None:
        if _MISSING_KC_POLICY == "abort":
            db.log_activity("agent_abort", f"conv={local_conv['id']} name={conversation_name} kc_missing")
            logger.warning(
                "Skipping KC recreation for local conv %d because policy=abort and name %s is missing",
                local_conv["id"],
                conversation_name,
            )
            return None
        kc_conv = kc_client.create_conversation(
            external_id=conversation_name,
            channel_type=local_conv.get("interface_type", "manual"),
            subject=local_conv.get("korechat_id"),
        )
        logger.info(
            "Recreated KC conversation %d for local conv %d via name %s",
            kc_conv["id"],
            local_conv["id"],
            conversation_name,
        )
    if linked_id != kc_conv.get("id"):
        db.conversation_set_kc_id(local_conv["id"], kc_conv.get("id"))
        local_conv["kc_chat_id"] = kc_conv.get("id")
    return kc_conv


# ---------------------------------------------------------------------------
# Inbound: external → KoreChat
# ---------------------------------------------------------------------------

def _forward_message(iface_row: dict, msg: dict) -> None:
    """Store routing metadata locally and push the message to KoreChat."""
    is_email = iface_row["type"] in {"classic_email", "gmail"}
    if is_email:
        msg = dict(validate_email_received(msg)["message"])
        msg["content"] = extract_latest_reply(msg.get("content", ""))
    ext_msg_id    = msg["external_message_id"]
    if is_email and db.external_message_exists(ext_msg_id):
        return
    ext_thread_id = msg["external_thread_id"]
    delivery = db.email_delivery_find_by_references(
        iface_row["id"],
        list(msg.get("reply_references") or []),
    )

    seeded_newsletter = False
    if delivery is not None:
        sender_address = parseaddr(str(msg.get("sender") or ""))[1] or str(msg.get("sender") or "")
        local_conv, seeded_newsletter = db.email_reply_conversation_get_or_create(
            iface_row["id"],
            delivery,
            sender_address,
        )
        local_conv_id = local_conv["id"]
    else:
        # Find or create the local routing entry for a non-newsletter email thread.
        local_conv = db.conversation_get_by_external_thread(ext_thread_id, iface_row["id"])
        if (
            local_conv is None
            and iface_row["type"] in {"classic_email", "gmail"}
            and (msg.get("reply_references") or is_reply_subject(msg.get("subject", "")))
        ):
            local_conv = db.conversation_find_email_reply(
                iface_row["id"],
                msg.get("subject", ""),
                msg.get("sender", ""),
                msg.get("reply_references"),
            )
        if local_conv is None:
            local_conv_id = db.conversation_create(
                interface_id       = iface_row["id"],
                external_thread_id = ext_thread_id,
                korechat_id        = msg.get("subject"),
                delivery_enabled   = True,
            )
            local_conv = db.conversation_get(local_conv_id)
            assert local_conv is not None
        else:
            local_conv_id = local_conv["id"]

    local_conv["interface_type"] = iface_row["type"]
    kc_conv = _resolve_kc_conversation(local_conv)
    if kc_conv is None:
        if is_email:
            raise RuntimeError(f"Email forwarding pending: no KoreChat conversation for {local_conv_id}")
        db.external_message_create(
            conversation_id=local_conv_id,
            external_message_id=ext_msg_id,
            direction="inbound",
            sender_display=msg.get("sender", ""),
        )
        return

    sender = msg.get("sender", "")
    if not is_email and not db.external_message_create(local_conv_id, ext_msg_id, "inbound", sender):
        return
    if delivery is not None and (seeded_newsletter or not db.external_message_get_last_inbound(local_conv_id)):
        kc_client.append_message(
            kc_conversation_id = kc_conv["id"],
            direction          = "outbound",
            content            = delivery["body"],
            sender_display     = "Newsletter",
            status             = "sent",
            delivery_eligible  = False,
            tags               = ["newsletter_context"],
            metadata           = {"email_import_key": f"newsletter:{delivery['publication_id']}"},
        )

    email = {k: v for k, v in msg.items() if k != "content"} if is_email else None
    if not str(msg.get("content") or "").strip():
        if is_email:
            db.external_message_create(local_conv_id, ext_msg_id, "inbound", sender, email=email)
        db.log_activity("empty_inbound", f"ext={ext_msg_id} conv={local_conv_id}")
        logger.warning("Stored empty inbound message %s without invoking KoreAgent", ext_msg_id)
        return

    chat_email = {k: v for k, v in email.items() if k != "mailbox_ref"} if email else None
    appended = kc_client.append_message(
        kc_conversation_id = kc_conv["id"],
        direction          = "inbound",
        content            = msg["content"],
        sender_display     = msg.get("from") or sender,
        metadata           = {"email_import_key": f"email:{ext_msg_id}", "email": chat_email} if is_email else None,
        response_payload   = {"correlate_reply": True} if is_email else None,
    )
    if is_email:
        db.external_message_create(local_conv_id, ext_msg_id, "inbound", sender,
                                   kc_message_id=appended["id"], email=email)
    db.log_activity("forwarded", f"ext={ext_msg_id} kc_conv={kc_conv['id']}")
    logger.info("Forwarded message %s → KC conv %d", ext_msg_id, kc_conv["id"])


def _drain_email(row: dict) -> None:
    for event in db.pending_email(row["id"]):
        _forward_message(row, event)


def _poll_inbound() -> None:
    interfaces = db.interface_list()
    now = time.monotonic()
    for row in interfaces:
        if not row["enabled"]:
            continue
        settings = json.loads(row.get("config_json", "{}"))
        interval = max(
            1,
            int(settings.get("receive_poll_interval", settings.get("poll_interval", cfg.get("poll_interval", 60)))),
        )
        with _timing_lock:
            if now < _next_receive_polls.get(row["id"], 0.0):
                continue
            _next_receive_polls[row["id"]] = now + interval
        try:
            is_email = row["type"] in {"classic_email", "gmail"}
            if is_email:
                _drain_email(row)
            adapter  = build_adapter(row)
            messages = adapter.poll()
            if is_email:
                for event in messages:
                    validate_email_received(event)
                db.queue_email(row["id"], messages)
                adapter.acknowledge_poll()
                _drain_email(row)
                continue
            for msg_data in messages:
                _forward_message(row, msg_data)
        except Exception as exc:
            logger.error("Inbound poll error on interface '%s': %s", row["name"], exc)


# ---------------------------------------------------------------------------
# Outbound: KoreChat → external interface
# ---------------------------------------------------------------------------

def _route_outbound_for_conversation(local_conv: dict) -> None:
    """Check a KC conversation for draft outbound messages and route them."""
    if not local_conv.get("delivery_enabled"):
        return
    kc_conv = _resolve_kc_conversation(local_conv)
    if kc_conv is None:
        return
    kc_conv_id = kc_conv["id"]
    try:
        messages = kc_client.get_messages(kc_conv_id, direction="outbound", status="draft")
    except RuntimeError as exc:
        logger.error("KC get_messages failed for conv %d: %s", kc_conv_id, exc)
        return

    draft_messages = [m for m in messages if m.get("status") == "draft"]
    if not draft_messages:
        return

    iface_row = db.interface_get(local_conv["interface_id"])
    if iface_row is None:
        logger.error("Interface %d not found for conv %d", local_conv["interface_id"], kc_conv_id)
        return

    adapter = build_adapter(iface_row)

    for msg in draft_messages:
        content = str(msg.get("content") or "")
        try:
            if not content.strip() or not msg.get("delivery_eligible", True) or kc_client.has_internal_message_tag(msg):
                kc_client.mark_message_suppressed(msg["id"])
                db.log_activity("delivery_suppressed", f"kc_msg={msg['id']} empty or internal-only output")
                continue
            receipt = f"kc:{msg['id']}"
            if db.external_message_exists(receipt):
                kc_client.mark_message_sent(msg["id"])
                continue
            parent = None
            if iface_row["type"] in {"classic_email", "gmail"} and msg.get("reply_to"):
                parent = db.email_parent(local_conv["id"], msg["reply_to"])
                if not parent and not (local_conv.get("delivery_recipient") or local_conv.get("delivery_list_id")):
                    raise RuntimeError(f"Missing parent email for draft {msg['id']}")
            if parent:
                deliveries = adapter.route_email_reply(local_conv["id"], content, parent)
            else:
                deliveries = adapter.route_reply(local_conv["id"], content)
            sent_email = None
            if parent and deliveries:
                sent_email = {"headers": {"message_id": deliveries[0]["message_id"]}}
            db.external_message_create(local_conv["id"], receipt, "outbound", email=sent_email)
            if not parent:
                _record_newsletter_publication(local_conv, iface_row, content, deliveries)
            kc_client.mark_message_sent(msg["id"])
            db.log_activity("routed", f"kc_msg={msg['id']} via {iface_row['name']}")
            logger.info("Routed KC message %d via '%s'", msg["id"], iface_row["name"])
        except Exception as exc:
            logger.error("route_reply failed for KC message %d: %s", msg["id"], exc)


def _route_outbound_event(event: dict) -> None:
    """Handle one KoreChat event addressed to KoreComms."""
    event_type = event.get("event_type")
    conversation = event.get("conversation") or {}
    kc_conv_id = event.get("conversation_id") or conversation.get("id")
    conversation_name = (conversation.get("external_id") or "").strip()

    if event_type == "conversation_deleted":
        payload = event["payload"]
        if isinstance(payload, str):
            payload = json.loads(payload)
        name = payload.get("external_id")
        deleted_id = payload["conversation_id"]
        if name:
            local_conv = db.conversation_get_by_name(name)
            if local_conv:
                db.conversation_delete(local_conv["id"], expected_chat_id=deleted_id, expected_name=name)
        kc_client.complete_event(event["id"], status="completed")
        return

    if event_type != "outbound_ready":
        kc_client.complete_event(event["id"], status="failed")
        logger.warning("Unexpected KC event type for KoreComms: %s", event_type)
        return

    if kc_conv_id is None:
        kc_client.complete_event(event["id"], status="failed")
        logger.error("Outbound event %s has no conversation_id", event.get("id"))
        return

    local_conv = None
    if conversation_name:
        local_conv = db.conversation_get_by_name(conversation_name)
    if local_conv is None:
        local_conv = db.conversation_get_by_kc_id(kc_conv_id)
    if local_conv is None:
        kc_client.complete_event(event["id"], status="failed")
        logger.error("No local conversation linked for KC conv %s", kc_conv_id)
        return

    # The event acknowledges that a draft is ready.  Delivery itself is picked
    # up by the per-interface send schedule, which honours each connection's
    # configured send polling interval.
    kc_client.complete_event(event["id"], status="completed")


def _drain_outbound_events() -> None:
    """Claim and handle all currently pending KoreChat outbound events."""
    while not _stop_event.is_set():
        try:
            event = kc_client.claim_next_event()
        except RuntimeError as exc:
            logger.error("KC claim_next_event failed: %s", exc)
            return
        if event is None:
            return
        try:
            _route_outbound_event(event)
        except Exception as exc:
            logger.error("Unhandled outbound event error for event %s: %s", event.get("id"), exc)


def _poll_outbound_scheduled() -> None:
    """Route draft replies according to the connection's send polling interval."""
    now = time.monotonic()
    conversations = db.conversation_list_with_kc_id()
    for iface in db.interface_list():
        if not iface["enabled"]:
            continue
        settings = json.loads(iface.get("config_json", "{}"))
        interval = max(1, int(settings.get("send_poll_interval", cfg.get("event_poll_interval", 1.0))))
        with _timing_lock:
            if now < _next_send_polls.get(iface["id"], 0.0):
                continue
            _next_send_polls[iface["id"]] = now + interval
        for local_conv in conversations:
            if local_conv["interface_id"] == iface["id"]:
                _route_outbound_for_conversation(local_conv)


# ---------------------------------------------------------------------------
# Polling loop
# ---------------------------------------------------------------------------

def _process_mailbox_cleanup() -> None:
    job = db.next_mailbox_cleanup()
    if job is None:
        return
    iface = db.interface_get(job["interface_id"])
    if not iface or not iface["enabled"]:
        return
    policy = job["policy"]
    if json.loads(iface["config_json"]).get("mailbox_deletion_policy") != policy:
        return
    try:
        adapter = build_adapter(iface)
        if not isinstance(adapter, (ClassicEmailInterface, GmailInterface)):
            raise ValueError("Not a mailbox connection")
        adapter.delete_original(json.loads(job["mailbox_ref"]), policy)
    except Exception as exc:
        # Provider exceptions may contain account details. Log only the error type.
        logger.error("Mailbox cleanup failed on connection %d: %s", iface["id"], type(exc).__name__)
        db.finish_mailbox_cleanup(job, type(exc).__name__)
    else:
        db.finish_mailbox_cleanup(job)


def _run(interval: int) -> None:
    logger.info(
        "Poller started (inbound_interval=%ss outbound_event_poll=%ss)",
        interval,
        _OUTBOUND_EVENT_POLL_SECS,
    )
    while not _stop_event.is_set():
        try:
            _drain_outbound_events()
            _poll_inbound()
            _poll_outbound_scheduled()
            _process_mailbox_cleanup()
        except Exception as exc:
            logger.error("Unexpected poller error: %s", exc)
        _stop_event.wait(_OUTBOUND_EVENT_POLL_SECS)
    logger.info("Poller stopped")


def start() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    with _timing_lock:
        _next_receive_polls.clear()
        _next_send_polls.clear()
    _stop_event.clear()
    interval = int(cfg.get("poll_interval", 60))
    _thread = threading.Thread(target=_run, args=(interval,), daemon=True, name="poller")
    _thread.start()


def stop() -> None:
    _stop_event.set()
    if _thread:
        _thread.join(timeout=5)
