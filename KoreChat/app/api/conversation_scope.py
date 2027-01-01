from typing import Annotated

from fastapi import HTTPException, Query

from app import database as db


AgentVersion = Annotated[int | None, Query(ge=1, le=2)]


def require_conversation(conversation_id: int, agent_version: int | None) -> None:
    conversation = db.conversation_get(conversation_id)
    if conversation is None or (agent_version is not None and conversation["agent_version"] != agent_version):
        raise HTTPException(status_code=404, detail="Conversation not found")
