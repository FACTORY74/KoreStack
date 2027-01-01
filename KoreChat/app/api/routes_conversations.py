# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Conversation-resource API for KoreChat. This module owns validation and HTTP semantics for
# conversation lifecycle, lookup, maintenance, and input history, while the database layer owns
# persistence. It emits stream notifications only after successful mutations so UI consumers can
# refresh without coupling the storage implementation to FastAPI.
# MARK: FUNCTIONS
# Function inventory:
# - _require_conversation: Implements the  require conversation operation for this module.
# - create_conversation: Creates conversation for this module.
# - get_conversation_by_external_id: Returns conversation by external id for this module.
# - get_conversation_turns_by_external_id: Returns conversation turns by external id for this module.
# - list_conversations: Lists conversations for this module.
# - get_conversation: Returns conversation for this module.
# - get_conversation_detail: Returns conversation detail for this module.
# - patch_conversation: Implements the patch conversation operation for this module.
# - clear_conversation_history: Clears conversation history for this module.
# - delete_conversation: Deletes conversation for this module.
# - get_retention / update_retention / cleanup_retention: Preview and apply retention.
# - get_conversation_input_history: Returns conversation input history for this module.
# - patch_conversation_input_history: Implements the patch conversation input history operation for this module.
# ====================================================================================================

from fastapi import APIRouter
from fastapi import HTTPException
from fastapi import Query
from fastapi.responses import Response

from app import database as db
from app.api.conversation_scope import AgentVersion, require_conversation
from app.api.state import INPUT_HISTORY_MAX
from app.models.api_models import ConversationCreateRequest
from app.models.api_models import ConversationPatchRequest
from app.models.api_models import RetentionCleanupRequest
from app.models.api_models import RetentionRequest
from app.models.api_models import InputHistoryAppendRequest
from app.runtime.stream import push_event


router = APIRouter()


@router.post("/api/conversations", status_code=201)
@router.post("/conversations", status_code=201, include_in_schema=False)
def create_conversation(req: ConversationCreateRequest):
    try:
        result = db.conversation_create(**req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    push_event("conv_created", result["id"])
    return result


@router.get("/api/conversations/by-external-id/{external_id}")
@router.get("/conversations/by-external-id/{external_id}", include_in_schema=False)
def get_conversation_by_external_id(external_id: str, agent_version: AgentVersion = None):
    conversation = db.conversation_get_by_external_id(external_id)
    if conversation is None or (agent_version is not None and conversation["agent_version"] != agent_version):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.get("/api/conversations/by-external-id/{external_id}/turns")
@router.get("/conversations/by-external-id/{external_id}/turns", include_in_schema=False)
def get_conversation_turns_by_external_id(external_id: str, agent_version: AgentVersion = None):
    messages = db.conversation_get_turns_by_external_id(external_id, agent_version)
    if messages is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"messages": messages}


@router.get("/api/conversations")
@router.get("/conversations", include_in_schema=False)
def list_conversations(
    status: str | None = Query(default=None),
    channel_type: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    agent_version: AgentVersion = None,
):
    return db.conversation_list(
        agent_version = agent_version,
        status       = status,
        channel_type = channel_type,
        limit        = limit,
        offset       = offset,
    )


@router.get("/api/conversations/{conversation_id}")
@router.get("/conversations/{conversation_id}", include_in_schema=False)
def get_conversation(conversation_id: int, agent_version: AgentVersion = None):
    conversation = db.conversation_get_with_messages(conversation_id, agent_version)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.get("/api/conversations/{conversation_id}/detail")
@router.get("/conversations/{conversation_id}/detail", include_in_schema=False)
def get_conversation_detail(conversation_id: int, agent_version: AgentVersion = None):
    detail = db.conversation_get_detail(conversation_id, agent_version)
    if detail is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return detail


@router.patch("/api/conversations/{conversation_id}")
@router.patch("/conversations/{conversation_id}", include_in_schema=False)
def patch_conversation(conversation_id: int, req: ConversationPatchRequest, agent_version: AgentVersion = None):
    if agent_version is not None:
        require_conversation(conversation_id, agent_version)
    result = db.conversation_update(
        conversation_id    = conversation_id,
        channel_type       = req.channel_type,
        status             = req.status,
        subject            = req.subject,
        protected          = req.protected,
        thread_summary     = req.thread_summary,
        scratchpad         = req.scratchpad,
        datasets           = req.datasets,
        working_data       = req.working_data,
        tools_active       = req.tools_active,
        file_cwd           = req.file_cwd,
        background_context = req.background_context,
        summarised_ids     = req.summarised_ids,
        token_estimate     = req.token_estimate,
        turn_count         = req.turn_count,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    push_event("conv_updated", conversation_id)
    return result


@router.delete("/api/conversations/{conversation_id}/history", status_code=204)
@router.delete("/conversations/{conversation_id}/history", status_code=204, include_in_schema=False)
def clear_conversation_history(conversation_id: int, agent_version: AgentVersion = None):
    if agent_version is not None:
        require_conversation(conversation_id, agent_version)
    if not db.conversation_clear_history(conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    push_event("conv_updated", conversation_id)
    return Response(status_code=204)


@router.delete("/api/conversations/{conversation_id}", status_code=204)
@router.delete("/conversations/{conversation_id}", status_code=204, include_in_schema=False)
def delete_conversation(conversation_id: int, agent_version: AgentVersion = None):
    if agent_version is not None:
        require_conversation(conversation_id, agent_version)
    if not db.conversation_delete(conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    push_event("conv_deleted", conversation_id)
    return Response(status_code=204)


@router.get("/api/maintenance/retention")
def get_retention():
    return db.retention_preview()


@router.patch("/api/maintenance/retention")
def update_retention(req: RetentionRequest):
    db.retention_update(req.days)
    return db.retention_preview()


@router.post("/api/maintenance/retention/cleanup")
def cleanup_retention(req: RetentionCleanupRequest):
    try:
        deleted_ids = db.retention_cleanup(req.days, req.ids)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    for conversation_id in deleted_ids:
        push_event("conv_deleted", conversation_id)
    return {
        "deleted_count": len(deleted_ids),
        "deleted_ids": deleted_ids,
    }


@router.get("/api/conversations/{conversation_id}/input-history")
@router.get("/conversations/{conversation_id}/input-history", include_in_schema=False)
def get_conversation_input_history(conversation_id: int, agent_version: AgentVersion = None):
    require_conversation(conversation_id, agent_version)
    return {"entries": db.conversation_get_input_history(conversation_id)}


@router.patch("/api/conversations/{conversation_id}/input-history")
@router.patch("/conversations/{conversation_id}/input-history", include_in_schema=False)
def patch_conversation_input_history(
    conversation_id: int, req: InputHistoryAppendRequest, agent_version: AgentVersion = None,
):
    require_conversation(conversation_id, agent_version)
    text = str(req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text cannot be empty")
    entries = db.conversation_append_input_history(conversation_id, text, INPUT_HISTORY_MAX)
    return {"entries": entries}
