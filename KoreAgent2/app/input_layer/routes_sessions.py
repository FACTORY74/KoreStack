# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# FastAPI route group for session lifecycle and run-event streaming endpoints.
#
# Registered into the FastAPI app by register_session_routes(), called from server.py.
# All dependencies (config, session load/save, SSE helpers, etc.) are injected at
# registration time — this module has no direct imports from server.py.
#
# Endpoints:
#   POST /sessions/{id}/prompt   -- execute slash commands directly; persist other prompts in KoreChat
#   GET  /sessions/{id}/history  -- full conversation history for a session (from KoreChat)
#   GET  /runs/{id}/stream       -- SSE: stream events for a specific enqueued run
#
# Key internals:
#   _slash_output()               -- SSE output callback during slash command execution
#
# Related modules:
#   - input_layer/server.py  -- registers this group; provides all injected dependencies
#   - orchestration.py       -- orchestrate_prompt, ConversationHistory
#   - slash_commands.py      -- handle_slash dispatches the command to domain handlers
#   - koreconv_input.py      -- shared KoreChat event worker that performs execution
# MARK: FUNCTIONS
# Primary types: PromptRequest.
# Function inventory:
# - register_session_routes: Registers session routes for this module.
# - post_prompt: Implements the post prompt operation for this module.
# - _observe_conversation_reply: Streams the shared worker's persisted reply to legacy callers.
# - get_session_history: Returns session history for this module.
# - delete_session: Deletes session for this module.
# - stream_run: Implements the stream run operation for this module.
# - _generate: Implements the  generate operation for this module.
# ====================================================================================================
import json
import queue
import threading
import time
import uuid

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from markdown import Markdown
from pydantic import BaseModel
from agent_variant import VERSION, WEBCHAT_PREFIX

from input_layer.slash_processing import process_slash_prompt


class PromptRequest(BaseModel):
    prompt: str
    agent_version: int | None = None


def _reply_markup(text: str) -> str:
    parser = Markdown(extensions=["tables", "fenced_code", "sane_lists", "nl2br"])
    parser.preprocessors.deregister("html_block")
    parser.inlinePatterns.deregister("html")
    return parser.convert(text)


def register_session_routes(
    app,
    *,
    config_getter,
    validate_session_id,
    make_run_event_queue,
    queue_run_event,
    finish_run_event_queue,
    handle_stoprun_immediate,
    load_session,
    save_session,
    create_session_context,
    clear_session_working_data,
    push_log_line,
    run_queues,
    run_queues_lock,
    sse,
    delete_session_state,
    kc_save_turn,
    get_session_turns,
    get_session_conversation,
    ensure_session_conversation,
    kc_submit_prompt,
    kc_get_messages,
    kc_set_session_name=None,
    kc_clear_session_history=None,
) -> None:
    @app.post("/api/sessions/{session_id}/prompt")
    @app.post("/sessions/{session_id}/prompt", include_in_schema=False)
    def post_prompt(session_id: str, body: PromptRequest):
        validate_session_id(session_id)
        if body.agent_version is not None and body.agent_version != VERSION:
            raise HTTPException(status_code=409, detail="Prompt sent to the wrong Agent version")
        config = config_getter()
        if not body.prompt or not body.prompt.strip():
            raise HTTPException(status_code=400, detail="prompt cannot be empty")
        if config is None:
            raise HTTPException(status_code=503, detail="API not yet initialised")

        prompt_text = body.prompt.strip()
        run_id = f"api_{session_id}_{uuid.uuid4().hex}"
        run_q = make_run_event_queue(run_id)
        submitted_at_ms = int(time.time() * 1000)
        if prompt_text.lower() == "/stoprun":
            handle_stoprun_immediate(run_id, run_q)
            return {"run_id": run_id, "session_id": session_id, "queued": True}

        if prompt_text.startswith("/"):
            queue_run_event(run_q, {
                "type":            "start",
                "run_id":          run_id,
                "prompt":          prompt_text,
                "submitted_at_ms": submitted_at_ms,
            }, priority=True)

            def _run_slash_command() -> None:
                try:
                    session_context = create_session_context(session_id=session_id, persist_path=None)
                    history = load_session(session_id)
                    if get_session_conversation(session_id) is None:
                        ensure_session_conversation(session_id)
                    streamed_output = False
                    deleted_current_session = False

                    def _slash_output(text: str, level: str = "info") -> None:
                        nonlocal streamed_output
                        push_log_line(f"[slash] {text}")
                        queue_run_event(
                            run_q,
                            {"type": "progress", "run_id": run_id, "text": text, "level": level},
                        )
                        streamed_output = True

                    def _clear_history() -> None:
                        history.clear()
                        session_context.clear()
                        clear_session_working_data(session_id)
                        if kc_clear_session_history is None:
                            raise RuntimeError("KoreChat history clearing is unavailable.")
                        kc_clear_session_history(session_id)
                        save_session(session_id, history, session_context, 0, 0)

                    def _switch_session(new_session_id: str, name: str) -> None:
                        if kc_set_session_name and name:
                            kc_set_session_name(new_session_id, name)
                        queue_run_event(
                            run_q,
                            {
                                "type": "switch_session",
                                "run_id": run_id,
                                "session_id": new_session_id,
                                "name": name,
                            },
                            priority=True,
                        )

                    def _rename_session(renamed_session_id: str, name: str) -> None:
                        queue_run_event(
                            run_q,
                            {
                                "type": "rename_session",
                                "run_id": run_id,
                                "session_id": renamed_session_id,
                                "name": name,
                            },
                            priority=True,
                        )

                    def _delete_session(deleted_session_id: str) -> None:
                        nonlocal deleted_current_session
                        delete_session_state(deleted_session_id)
                        deleted_current_session = deleted_current_session or deleted_session_id == session_id

                    slash_response = process_slash_prompt(
                        prompt_text,
                        config=config,
                        output=_slash_output,
                        clear_history=_clear_history,
                        session_context=session_context,
                        session_id=session_id,
                        switch_session=_switch_session,
                        rename_session=_rename_session,
                        delete_session_state=_delete_session,
                    )
                    response_event = {
                        "type": "response",
                        "run_id": run_id,
                        "response": slash_response,
                        "tokens": 0,
                        "tps": "0",
                        "elapsed_ms": int(time.time() * 1000) - submitted_at_ms,
                    }
                    if not streamed_output:
                        queue_run_event(run_q, response_event, priority=True)
                    if not deleted_current_session:
                        threading.Thread(
                            target=kc_save_turn,
                            args=(session_id, prompt_text, slash_response),
                            kwargs={
                                "response_metadata": {
                                    "telemetry": {
                                        "context_tokens": 0,
                                        "tokens_per_second": "0",
                                        "elapsed_ms": response_event["elapsed_ms"],
                                    },
                                },
                                "inbound_tags": ["slashcommand"],
                                "outbound_tags": ["slashcommand_response"],
                            },
                            daemon=True,
                        ).start()
                except Exception as exc:
                    queue_run_event(
                        run_q,
                        {"type": "error", "run_id": run_id, "message": str(exc)},
                        priority=True,
                    )
                finally:
                    finish_run_event_queue(run_id)

            threading.Thread(target=_run_slash_command, daemon=True).start()
            return {"run_id": run_id, "session_id": session_id, "queued": True}

        # KoreChat is the one durable input boundary.  This compatibility endpoint
        # contributes an inbound message and only observes the shared event worker;
        # it never invokes the LLM itself.
        submitted = kc_submit_prompt(session_id, prompt_text)
        if not isinstance(submitted, dict):
            raise HTTPException(status_code=503, detail="Could not record prompt in KoreChat")
        conversation_id = int(submitted["conversation_id"])
        message_id      = int(submitted["message_id"])
        queue_run_event(run_q, {
            "type":            "start",
            "run_id":          run_id,
            "prompt":          prompt_text,
            "submitted_at_ms": submitted_at_ms,
        }, priority=True)

        def _observe_conversation_reply() -> None:
            deadline = time.monotonic() + 1800
            last_error = ""
            try:
                while time.monotonic() < deadline:
                    try:
                        messages = kc_get_messages(conversation_id, message_id)
                    except Exception as exc:
                        last_error = str(exc)
                        time.sleep(1)
                        continue
                    if isinstance(messages, list):
                        replies = [
                            item for item in messages
                            if item.get("direction") == "outbound" and int(item.get("id") or 0) > message_id
                        ]
                        if replies:
                            outbound = replies[-1]
                            reply = str(outbound.get("content") or "").strip()
                            raw_metadata = outbound.get("metadata")
                            if isinstance(raw_metadata, dict):
                                metadata = raw_metadata
                            elif isinstance(raw_metadata, str):
                                try:
                                    metadata = json.loads(raw_metadata) if raw_metadata.strip() else {}
                                except json.JSONDecodeError:
                                    metadata = {}
                            else:
                                metadata = {}
                            telemetry = metadata.get("telemetry") if isinstance(metadata, dict) else {}
                            session_switch = metadata.get("session_switch") if isinstance(metadata, dict) else None
                            if not isinstance(session_switch, dict):
                                session_switch = None
                            queue_run_event(run_q, {
                                "type":       "response",
                                "run_id":     run_id,
                                "response":   reply,
                                "tokens":     int(telemetry.get("context_tokens") or 0),
                                "completion_tokens": telemetry.get("completion_tokens"),
                                "context_window": int(telemetry.get("context_window") or 0),
                                "tps":        str(telemetry.get("tokens_per_second") or "0"),
                                "elapsed_ms": int(telemetry.get("elapsed_ms") or (int(time.time() * 1000) - submitted_at_ms)),
                                "created_at": outbound.get("created_at"),
                                "session_switch": session_switch,
                            }, priority=True)
                            return
                    time.sleep(1)
                queue_run_event(run_q, {
                    "type":    "error",
                    "run_id":  run_id,
                    "message": f"Timed out waiting for the shared Agent response: {last_error}".rstrip(": "),
                }, priority=True)
            except Exception as exc:
                queue_run_event(run_q, {"type": "error", "run_id": run_id, "message": str(exc)}, priority=True)
            finally:
                finish_run_event_queue(run_id)

        threading.Thread(target=_observe_conversation_reply, daemon=True).start()
        return {"run_id": run_id, "session_id": session_id, "queued": True}

    @app.get("/api/sessions/{session_id}/history")
    @app.get("/sessions/{session_id}/history", include_in_schema=False)
    def get_session_history(session_id: str, wait_for_reply: bool = False, render: bool = False):
        validate_session_id(session_id)
        conv = get_session_conversation(session_id, refresh=True)
        if conv is None:
            conv = ensure_session_conversation(session_id)
        status = conv.get("status") if isinstance(conv, dict) else None
        # A returning browser has no run stream. Avoid reloading the whole transcript
        # on each poll while KoreChat is still waiting for the reply.
        if wait_for_reply and status in {"waiting_agent", "agent_processing"}:
            return {"session_id": session_id, "status": status}
        turns = get_session_turns(session_id)
        if render:
            turns = turns[:-200] + [
                {**turn, "markup": _reply_markup(turn["content"])} if turn["role"] == "assistant" else turn
                for turn in turns[-200:]
            ]
        title = session_id
        if isinstance(conv, dict):
            subject = str(conv.get("subject") or "").strip()
            external_id = str(conv.get("external_id") or "")
            title = subject or external_id.removeprefix(WEBCHAT_PREFIX) or session_id
        return {"session_id": session_id, "title": title, "turns": turns, "status": status}

    @app.delete("/api/sessions/{session_id}")
    @app.delete("/sessions/{session_id}", include_in_schema=False)
    def delete_session(session_id: str):
        """Delete all persisted state for a session."""
        validate_session_id(session_id)
        delete_session_state(session_id)
        return {"ok": True, "session_id": session_id}

    @app.get("/api/runs/{run_id}/stream")
    @app.get("/runs/{run_id}/stream", include_in_schema=False)
    def stream_run(run_id: str, render: bool = False):
        with run_queues_lock:
            run_q = run_queues.get(run_id)
        if run_q is None:
            raise HTTPException(status_code=404, detail="Run ID not found or already completed")

        def _generate():
            while True:
                try:
                    item = run_q.get(timeout=2.0)
                    if item is None:
                        with run_queues_lock:
                            run_queues.pop(run_id, None)
                        yield sse({"type": "done", "run_id": run_id})
                        break
                    if render and item.get("type") == "response":
                        item = {**item, "markup": _reply_markup(item["response"])}
                    yield sse(item)
                except queue.Empty:
                    yield ": keepalive\n\n"

        return StreamingResponse(_generate(), media_type="text/event-stream")
