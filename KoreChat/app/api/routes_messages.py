# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Message and turn API for KoreChat conversations. Individual-message routes support asynchronous
# input and output, whereas the turn route records a matched inbound/outbound pair atomically.
# This is also the boundary that translates message direction into conversation state and queued
# agent work, leaving event and message persistence to the database layer.
# MARK: FUNCTIONS
# Function inventory:
# - _require_conversation: Implements the  require conversation operation for this module.
# - append_message: Appends message for this module.
# - append_turn: Appends turn for this module.
# - list_messages: Lists messages for this module.
# - patch_message: Implements the patch message operation for this module.
# ====================================================================================================

from fastapi import APIRouter
from fastapi import HTTPException
from fastapi import Query

from app import database as db
from app.api.conversation_scope import AgentVersion, require_conversation
from app.models.api_models import MessageAppendRequest
from app.models.api_models import MessagePatchRequest
from app.models.api_models import TurnAppendRequest
from app.runtime.stream import push_event


router = APIRouter()


@router.post("/api/conversations/{conversation_id}/messages", status_code=201)
@router.post("/conversations/{conversation_id}/messages", status_code=201, include_in_schema=False)
def append_message(conversation_id: int, req: MessageAppendRequest, agent_version: AgentVersion = None):
    require_conversation(conversation_id, agent_version)
    correlated = bool((req.response_payload or {}).get("correlate_reply"))
    message = db.message_append(
        conversation_id = conversation_id,
        direction       = req.direction,
        content         = req.content,
        sender_display  = req.sender_display,
        status          = req.status,
        delivery_eligible = req.delivery_eligible,
        metadata        = req.metadata,
        tags            = req.tags,
        response_payload = req.response_payload if correlated else None,
    )
    if message.pop("replayed", False):
        return message
    if req.direction == "inbound":
        if not correlated:
            db.ensure_response_needed_event(conversation_id, payload=req.response_payload or {})
        db.conversation_update(conversation_id=conversation_id, status="waiting_agent")
    elif req.direction == "outbound":
        db.clear_pending_response_needed_events(conversation_id)
        db.conversation_update(conversation_id=conversation_id, status="active")
    push_event("message_added", conversation_id)
    return message


@router.post("/api/conversations/{conversation_id}/turns")
@router.post("/conversations/{conversation_id}/turns", include_in_schema=False)
def append_turn(conversation_id: int, req: TurnAppendRequest, agent_version: AgentVersion = None):
    require_conversation(conversation_id, agent_version)
    inbound_content = str(req.inbound_content or "").strip()
    outbound_content = str(req.outbound_content or "").strip()
    if not inbound_content or not outbound_content:
        raise HTTPException(status_code=400, detail="Both inbound_content and outbound_content are required")
    result = db.conversation_append_turn(
        conversation_id                = conversation_id,
        inbound_content                = inbound_content,
        outbound_content               = outbound_content,
        inbound_sender                 = req.inbound_sender,
        outbound_sender                = req.outbound_sender,
        token_estimate                 = req.token_estimate,
        outbound_metadata              = req.outbound_metadata,
        inbound_tags                   = req.inbound_tags,
        outbound_tags                  = req.outbound_tags,
        outbound_delivery_eligible = req.outbound_delivery_eligible,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    push_event("message_added", conversation_id)
    push_event("conv_updated", conversation_id)
    return result


@router.get("/api/conversations/{conversation_id}/messages")
@router.get("/conversations/{conversation_id}/messages", include_in_schema=False)
def list_messages(
    conversation_id: int,
    direction: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    latest: bool = False,
    summarised: bool | None = None,
    after_id: int = Query(default=0, ge=0),
    through_id: int | None = Query(default=None, ge=1),
    reply_to: int | None = Query(default=None, ge=1),
    status: str | None = None,
    agent_version: AgentVersion = None,
):
    require_conversation(conversation_id, agent_version)
    return db.message_list(
        conversation_id = conversation_id,
        direction       = direction,
        limit           = limit,
        latest          = latest,
        summarised      = summarised,
        after_id        = after_id,
        through_id      = through_id,
        reply_to        = reply_to,
        status          = status,
    )


@router.patch("/api/messages/{message_id}")
@router.patch("/messages/{message_id}", include_in_schema=False)
def patch_message(message_id: int, req: MessagePatchRequest, agent_version: AgentVersion = None):
    result = db.message_update(
        agent_version = agent_version,
        message_id = message_id,
        status     = req.status,
        tags       = req.tags,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Message not found")
    return result
