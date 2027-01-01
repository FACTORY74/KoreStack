from __future__ import annotations

# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Conversation-oriented KoreChat database operations.
#
# Owns:
#   - conversation creation / lookup by id or external id
#   - detail views that join conversations with messages and events
#   - subject / profile / protected-field updates
#   - session-state decoding for scratchpad, datasets, and input-history payloads
#
# Boundary:
#   - message append / turn persistence lives in db_messages.py
#   - event queue semantics live in db_events.py
# MARK: FUNCTIONS
# Function inventory:
# - _message_to_dict: Implements the  message to dict operation for this module.
# - conversation_create: Implements the conversation create operation for this module.
# - conversation_get_by_external_id: Implements the conversation get by external id operation for this module.
# - conversation_get: Implements the conversation get operation for this module.
# - conversation_get_turns_by_external_id: Implements the conversation get turns by external id operation for this module.
# - conversation_get_detail: Implements the conversation get detail operation for this module.
# - conversation_get_with_messages: Implements the conversation get with messages operation for this module.
# - conversation_list: Implements the conversation list operation for this module.
# - conversation_update: Implements the conversation update operation for this module.
# - conversation_get_input_history: Implements the conversation get input history operation for this module.
# - conversation_set_input_history: Implements the conversation set input history operation for this module.
# - conversation_append_input_history: Implements the conversation append input history operation for this module.
# - conversation_clear_history: Clears persisted conversation history and context for this module.
# - conversation_delete: Implements the conversation delete operation for this module.
# - retention_preview / retention_update / retention_cleanup: Manage server retention.
# - conversation_counts: Implements the conversation counts operation for this module.
# ====================================================================================================

import json
import sqlite3
from datetime import datetime
from datetime import timedelta
from datetime import timezone

from .common import _conn
from .common import _decode_message_metadata
from .common import _decode_session_state_fields
from .common import _default_profile
from .common import _now
from .common import _row_to_dict


def _message_to_dict(row: sqlite3.Row) -> dict:
    message = _row_to_dict(row)
    _decode_message_metadata(message)
    return message


def conversation_create(
    channel_type: str,
    subject: str | None = None,
    background_context: str = "",
    profile: str | None = None,
    external_id: str | None = None,
    protected: bool | None = None,
    tools_active: list[str] | None = None,
    agent_version: int = 1,
) -> dict:
    if type(agent_version) is not int or agent_version not in (1, 2):
        raise ValueError("agent_version must be 1 or 2")
    now             = _now()
    profile         = profile or _default_profile(channel_type)
    protected_value = int(bool(protected))
    tools_active_payload = json.dumps(tools_active if isinstance(tools_active, list) else [])
    with _conn() as connection:
        try:
            cur = connection.execute(
                """
                INSERT INTO conversations
                    (channel_type, profile, status, subject, protected, external_id, thread_summary, scratchpad, datasets,
                     tools_active, background_context, token_estimate, turn_count,
                     last_activity_at, created_at, updated_at, agent_version)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (channel_type, profile, "active", subject, protected_value, external_id, "", "{}", "{}",
                 tools_active_payload, background_context, 0, 0, now, now, now, agent_version),
            )
            row_id = cur.lastrowid
        except sqlite3.IntegrityError:
            if external_id is None:
                raise
            existing = connection.execute(
                "SELECT id, agent_version FROM conversations WHERE external_id = ? LIMIT 1",
                (external_id,),
            ).fetchone()
            if existing is None:
                raise
            if existing["agent_version"] != agent_version:
                raise ValueError("external_id belongs to another agent version") from None
            row_id = existing["id"]
    return conversation_get(row_id)


def conversation_get_by_external_id(external_id: str) -> dict | None:
    with _conn() as connection:
        row = connection.execute("SELECT * FROM conversations WHERE external_id = ? LIMIT 1", (external_id,)).fetchone()
    if row is None:
        return None
    result = _row_to_dict(row)
    _decode_session_state_fields(result, label=f"conversation external_id={external_id}")
    return result


def conversation_get(conversation_id: int) -> dict | None:
    with _conn() as connection:
        row = connection.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
    if row is None:
        return None
    result = _row_to_dict(row)
    _decode_session_state_fields(result, label=f"conversation {conversation_id}")
    return result


def conversation_get_turns_by_external_id(external_id: str, agent_version: int | None = None) -> list[dict] | None:
    with _conn() as connection:
        conv_row = connection.execute(
            "SELECT id, agent_version FROM conversations WHERE external_id = ?", (external_id,)
        ).fetchone()
        if conv_row is None or (agent_version is not None and conv_row["agent_version"] != agent_version):
            return None
        msg_rows = connection.execute(
            "SELECT * FROM (SELECT * FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT 1000) ORDER BY id",
            (conv_row["id"],),
        ).fetchall()
    return [_message_to_dict(row) for row in msg_rows]


def conversation_get_detail(conversation_id: int, agent_version: int | None = None) -> dict | None:
    with _conn() as connection:
        conv_row = connection.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if conv_row is None or (agent_version is not None and conv_row["agent_version"] != agent_version):
            return None
        conv = _row_to_dict(conv_row)
        _decode_session_state_fields(conv, label=f"conversation {conversation_id}")
        msg_rows = connection.execute(
            "SELECT * FROM (SELECT * FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT 500) ORDER BY id",
            (conversation_id,),
        ).fetchall()
        evt_rows = connection.execute(
            "SELECT * FROM events WHERE conversation_id = ? ORDER BY created_at DESC LIMIT 100",
            (conversation_id,),
        ).fetchall()
    return {
        "conversation": conv,
        "messages":     [_message_to_dict(row) for row in msg_rows],
        "events":       [_row_to_dict(row) for row in evt_rows],
    }


def conversation_get_with_messages(conversation_id: int, agent_version: int | None = None) -> dict | None:
    conv = conversation_get(conversation_id)
    if conv is None or (agent_version is not None and conv["agent_version"] != agent_version):
        return None
    with _conn() as connection:
        rows = connection.execute(
            """
            SELECT * FROM messages
            WHERE conversation_id = ?
            ORDER BY id ASC
            """,
            (conversation_id,),
        ).fetchall()
    conv["messages"] = [_message_to_dict(row) for row in rows]
    return conv


def conversation_list(
    status: str | None = None,
    channel_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
    agent_version: int | None = None,
) -> list[dict]:
    query  = "SELECT * FROM conversations WHERE 1=1"
    params: list = []
    if status:
        query += " AND status = ?"
        params.append(status)
    if channel_type:
        query += " AND channel_type = ?"
        params.append(channel_type)
    if agent_version is not None:
        query += " AND agent_version = ?"
        params.append(agent_version)
    query += " ORDER BY last_activity_at DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    with _conn() as connection:
        rows = connection.execute(query, params).fetchall()
    result = []
    for row in rows:
        item = _row_to_dict(row)
        _decode_session_state_fields(item, label=f"conversation {item.get('id')}")
        result.append(item)
    return result


def conversation_update(
    conversation_id: int,
    channel_type: str | None = None,
    status: str | None = None,
    subject: str | None = None,
    protected: bool | None = None,
    thread_summary: str | None = None,
    scratchpad: dict | None = None,
    datasets: dict | None = None,
    working_data: dict | None = None,
    tools_active: list[str] | None = None,
    file_cwd: str | None = None,
    background_context: str | None = None,
    token_estimate: int | None = None,
    turn_count: int | None = None,
    summarised_ids: list[int] | None = None,
) -> dict | None:
    now    = _now()
    fields = ["updated_at = ?"]
    params = [now]
    if channel_type is not None:
        fields.append("channel_type = ?")
        params.append(channel_type)
    if status is not None:
        fields.append("status = ?")
        params.append(status)
    if subject is not None:
        fields.append("subject = ?")
        params.append(subject)
    if thread_summary is not None:
        fields.append("thread_summary = ?")
        params.append(thread_summary)
    if scratchpad is not None:
        fields.append("scratchpad = ?")
        params.append(json.dumps(scratchpad))
    if datasets is not None:
        fields.append("datasets = ?")
        params.append(json.dumps(datasets))
    if working_data is not None:
        fields.append("working_data = ?")
        params.append(json.dumps(working_data))
    if tools_active is not None:
        fields.append("tools_active = ?")
        params.append(json.dumps(tools_active))
    if file_cwd is not None:
        fields.append("file_cwd = ?")
        params.append(str(file_cwd).strip())
    if background_context is not None:
        fields.append("background_context = ?")
        params.append(background_context)
    if token_estimate is not None:
        fields.append("token_estimate = ?")
        params.append(token_estimate)
    if turn_count is not None:
        fields.append("turn_count = ?")
        params.append(turn_count)
    if len(fields) > 1 or protected is None:
        fields.append("last_activity_at = ?")
        params.append(now)
    if protected is not None:
        fields.append("protected = ?")
        params.append(int(protected))
    params.append(conversation_id)
    with _conn() as connection:
        connection.execute(f"UPDATE conversations SET {', '.join(fields)} WHERE id = ?", params)
        if summarised_ids and background_context:
            connection.executemany(
                "UPDATE messages SET metadata=json_set(CASE WHEN json_valid(metadata) THEN metadata ELSE '{}' END, '$.summarised', 1) "
                "WHERE conversation_id=? AND id=?",
                [(conversation_id, message_id) for message_id in summarised_ids],
            )
    return conversation_get(conversation_id)


def conversation_get_input_history(conversation_id: int) -> list:
    with _conn() as connection:
        row = connection.execute("SELECT input_history FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
    if row is None:
        return []
    try:
        return json.loads(row["input_history"] or "[]")
    except json.JSONDecodeError:
        return []


def conversation_set_input_history(conversation_id: int, history: list) -> None:
    now = _now()
    with _conn() as connection:
        connection.execute(
            "UPDATE conversations SET input_history = ?, updated_at = ? WHERE id = ?",
            (json.dumps(history), now, conversation_id),
        )


def conversation_append_input_history(conversation_id: int, text: str, max_entries: int) -> list[str]:
    now = _now()
    with _conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT input_history FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if row is None:
            connection.execute("COMMIT")
            return []
        try:
            entries = json.loads(row["input_history"] or "[]")
        except json.JSONDecodeError:
            entries = []
        if not isinstance(entries, list):
            entries = []
        entries = [entry for entry in entries if entry != text]
        entries.append(text)
        if len(entries) > max_entries:
            entries = entries[-max_entries:]
        connection.execute(
            "UPDATE conversations SET input_history = ?, updated_at = ? WHERE id = ?",
            (json.dumps(entries), now, conversation_id),
        )
        connection.execute("COMMIT")
    return entries


def conversation_clear_history(conversation_id: int) -> bool:
    """Delete message history and reset all model-facing accumulated context."""
    now = _now()
    with _conn() as connection:
        row = connection.execute("SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if row is None:
            return False
        connection.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
        connection.execute(
            """
            UPDATE conversations
            SET thread_summary = '', background_context = '', input_history = '[]',
                token_estimate = 0, turn_count = 0, updated_at = ?, last_activity_at = ?
            WHERE id = ?
            """,
            (now, now, conversation_id),
        )
    return True


def _delete_tx(connection: sqlite3.Connection, row: sqlite3.Row) -> None:
    conversation_id = row["id"]
    connection.execute("DELETE FROM events WHERE conversation_id = ?", (conversation_id,))
    connection.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
    payload = {"conversation_id": conversation_id, "external_id": row["external_id"] or ""}
    connection.execute(
        "INSERT INTO events (conversation_id, event_type, payload, created_at) "
        "VALUES (NULL, 'conversation_deleted', ?, ?)",
        (json.dumps(payload), _now()),
    )


def conversation_delete(conversation_id: int) -> bool:
    with _conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT id, external_id FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if row is None:
            return False
        _delete_tx(connection, row)
    return True


def _retention_days(connection: sqlite3.Connection) -> int:
    return connection.execute("SELECT days FROM retention WHERE id = 1").fetchone()["days"]


def _eligible_rows(connection: sqlite3.Connection, cutoff: str) -> list[sqlite3.Row]:
    return connection.execute("""
        SELECT id, external_id, subject, channel_type, agent_version, last_activity_at
        FROM conversations c
        WHERE julianday(coalesce(last_activity_at, created_at)) < julianday(?)
          AND protected = 0 AND status NOT IN ('waiting_agent', 'agent_processing')
          AND NOT EXISTS (
              SELECT 1 FROM events e WHERE e.conversation_id = c.id
                AND e.status IN ('pending', 'claimed')
          )
          AND NOT EXISTS (
              SELECT 1 FROM messages m WHERE m.conversation_id = c.id
                AND CASE WHEN json_valid(metadata)
                    THEN json_extract(metadata, '$.status') IN ('draft', 'pending', 'queued', 'sending')
                    ELSE 1 END
          )
        ORDER BY last_activity_at, id
    """, (cutoff,)).fetchall()


def retention_preview() -> dict:
    with _conn() as connection:
        connection.execute("BEGIN")
        days = _retention_days(connection)
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        protected_count = connection.execute("""
            SELECT count(*) FROM conversations
            WHERE protected = 1 AND julianday(coalesce(last_activity_at, created_at)) < julianday(?)
        """, (cutoff,)).fetchone()[0]
        candidates = [dict(row) for row in _eligible_rows(connection, cutoff)]
    return {"days": days, "candidates": candidates, "protected_count": protected_count}


def retention_update(days: int) -> None:
    with _conn() as connection:
        connection.execute("UPDATE retention SET days = ? WHERE id = 1", (days,))


def retention_cleanup(days: int | None = None, ids: list[int] | None = None) -> list[int]:
    """Only the scheduled reaper omits both preview parameters."""
    with _conn() as connection:
        connection.execute("BEGIN IMMEDIATE")
        current_days = _retention_days(connection)
        if (days is None) != (ids is None) or (days is not None and days != current_days):
            raise ValueError("Retention setting changed; refresh the preview")
        cutoff = (datetime.now(timezone.utc) - timedelta(days=current_days)).isoformat()
        selected = set(ids) if ids is not None else None
        deleted = []
        for row in _eligible_rows(connection, cutoff):
            if selected is None or row["id"] in selected:
                _delete_tx(connection, row)
                deleted.append(row["id"])
    return deleted


def conversation_counts() -> dict:
    with _conn() as connection:
        rows = connection.execute("SELECT status, COUNT(*) as n FROM conversations GROUP BY status").fetchall()
    return {row["status"]: row["n"] for row in rows}
