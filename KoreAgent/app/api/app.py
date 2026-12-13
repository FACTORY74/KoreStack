# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# FastAPI application exposing the KoreAgent engine as a REST + SSE service.
# The app module now acts primarily as composition glue: shared state lives in
# api/state.py, log fan-out helpers in api/log_state.py, and auxiliary route
# groups in dedicated route modules.
# MARK: FUNCTIONS
# Function inventory:
# - _get_korechat_base_url: Implements the  get korechat base url operation for this module.
# - get_completions: Returns completions for this module.
# - settings_sandbox_get: Implements the settings sandbox get operation for this module.
# - settings_sandbox_post: Implements the settings sandbox post operation for this module.
# - settings_webskills_get: Implements the settings webskills get operation for this module.
# - settings_webskills_post: Implements the settings webskills post operation for this module.
# - push_log_line: Implements the push log line operation for this module.
# - _kc_get: Implements the  kc get operation for this module.
# - _kc_patch: Implements the  kc patch operation for this module.
# - _kc_delete: Implements the  kc delete operation for this module.
# - _kc_conversation_id_for_session: Implements the  kc conversation id for session operation for this module.
# - _kc_get_conversation_for_session: Implements the  kc get conversation for session operation for this module.
# - _delete_session_state: Implements the  delete session state operation for this module.
# - clear_conversation_workspace: Clears conversation workspace for this module.
# ====================================================================================================

import sys
import os
from pathlib import Path

_code_dir = str(Path(__file__).resolve().parent.parent)
if _code_dir not in sys.path:
    sys.path.insert(0, _code_dir)
_KORECOMMON_PARENT = next((parent for parent in Path(__file__).resolve().parents if (parent / "KoreCommon").is_dir()), None)
if _KORECOMMON_PARENT is not None and str(_KORECOMMON_PARENT) not in sys.path:
    sys.path.insert(0, str(_KORECOMMON_PARENT))

import json

from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.middleware.cors import CORSMiddleware

from KoreCommon.service_app import register_endpoint_manifest
from agent.orchestration.engine import ConversationHistory
from agent.orchestration.engine import SessionContext
from agent.orchestration.engine import _filter_web_skills
from agent.orchestration.engine import get_sandbox_enabled
from agent.orchestration.engine import get_web_skills_enabled
from agent.orchestration.engine import orchestrate_prompt
from agent.orchestration.engine import request_stop
from agent.orchestration.engine import set_sandbox_enabled
from agent.orchestration.engine import set_web_skills_enabled
from api.log_state import get_latest_log_file as _get_latest_log_file
from api.log_state import get_log_backfill as _get_log_backfill
from api.log_state import get_log_subscribers
from api.log_state import get_log_subscribers_lock
from api.log_state import push_log_line as _push_log_line
from api.routes_input_history import register_input_history_routes
from api.routes_session_switch import register_session_switch_routes
from api.routes_skills import register_skills_routes
from api.routes_skill_manager import register_skill_manager_routes
from api.state import finish_run_event_queue
from api.state import format_sse as _sse
from api.state import get_config as _get_config
from api.state import get_latest_log_path
from api.state import get_run_event_queues
from api.state import get_run_queues_lock
from api.state import get_shutdown_event
from api.state import get_startup_state_snapshot
from api.state import make_run_event_queue
from api.state import pop_pending_switch as _pop_pending_switch
from api.state import queue_run_event
from api.state import set_latest_log_path as _set_latest_log_path
from api.state import set_pending_switch as _set_pending_switch
from api.state import validate_session_id as _validate_session_id
from api.routes_work_packet import register_work_packet_routes
from input_layer.korechat_proxy_routes import register_korechat_proxy_routes
from input_layer.routes_logs import register_log_routes
from input_layer.routes_sessions import register_session_routes
from input_layer.routes_status import register_status_routes
from input_layer.routes_queue import register_queue_routes
from input_layer.server_static import register_static_routes
from llm_client import call_llm_chat
from llm_client import call_system_one
from llm_client import get_active_host
from llm_client import get_active_model
from llm_client import get_active_system_one_model
from llm_client import get_active_max_predict
from llm_client import get_active_num_ctx
from llm_client import get_ollama_offload_mode
from llm_client import get_ollama_sampling_config
from llm_client import get_ollama_ps_rows
from llm_client import is_llm_running
from llm_client import list_ollama_models
from execution_queue import task_queue
from persistent_tasks import TaskStore
from api.routes_tasks import agent_step, register_task_routes
from utils.workspace_utils import get_controldata_dir, get_user_data_dir
from working_data import build_persisted_working_data_payload
from working_data import hydrate_working_data
from working_data import working_data_clear
from working_data import working_data_save
from sessions.service import SessionService
from sessions.tool_selection import ALWAYS_ON_TOOL_NAMES
from sessions.tool_selection import clear_session_tools_active
from sessions.tool_selection import get_selected_tools
from sessions.tool_selection import set_selected_tools
from skill_executor import build_catalog_gates
from skill_executor import execute_tool_call
from skills_catalog_builder import build_tool_definitions
from skill_manager import skill_manager
from utils.runtime_logger import SessionLogger
from utils.runtime_logger import create_log_file_path
from utils.suite_version import get_suite_version
from utils.workspace_utils import get_logs_dir
import sessions.korechat_client as _kc_client
from web_tools_state import WEB_TOOL_NAMES


_LOG_DIR = get_logs_dir()
_WEB_DIR = Path(
    os.environ.get(
        "KORE_KOREAGENT_UI_DIR",
        str(Path(__file__).resolve().parents[3] / "KoreUI" / "KoreAgent" / "ui"),
    )
).resolve()
_UI_ELEMENTS_ASSETS = Path(
    os.environ.get(
        "KORE_UIELEMENTS_ASSETS_DIR",
        str(Path(__file__).resolve().parents[3] / "KoreUI" / "UIElements" / "assets"),
    )
).resolve()
_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]
_COMPACT_FILL_PCT = 0.65
_QUEUE_PREVIEW_LIMIT = 10
_LOG_POLL_SECS = 1.0
_LOG_TAIL_LINES = 200


def _agent_readiness() -> dict:
    startup = get_startup_state_snapshot()
    status = str(startup.get("service_status") or "starting")
    if status not in {"ready", "degraded", "starting", "unready"}:
        status = "unready"
    return {
        "status": status,
        "message": startup.get("message", ""),
        "dependencies": startup.get("dependencies") or {},
    }


app = FastAPI(title="KoreAgent API")
register_endpoint_manifest(
    app,
    service_key="koreagent",
    service_label="KoreAgent",
    readiness_getter=_agent_readiness,
)
register_skill_manager_routes(app, manager=skill_manager)
skill_manager.register_manifest(_WORKSPACE_ROOT / "KoreAgent" / "app" / "system_skills" / "skills_catalog.json")
skill_manager.start_catalog_exporter()


app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_methods=["*"],
    allow_headers=["*"],
)


def _get_korechat_base_url() -> str | None:
    base_url = _kc_client.get_base_url()
    if base_url:
        return base_url.rstrip("/")

    defaults_path = _WEB_DIR.parent.parent.parent / "config" / "korestack_config.json"
    try:
        raw = json.loads(defaults_path.read_text(encoding="utf-8")) if defaults_path.exists() else {}
    except Exception:
        return None

    configured = str(raw.get("korechaturl", "")).strip().rstrip("/")
    if configured:
        return configured

    network = raw.get("network") if isinstance(raw.get("network"), dict) else {}
    services = raw.get("services") if isinstance(raw.get("services"), dict) else {}
    korechat = services.get("korechat") if isinstance(services.get("korechat"), dict) else {}
    port = korechat.get("port")
    if port is None:
        return None
    host = str(network.get("host") or "127.0.0.1").strip() or "127.0.0.1"
    return f"http://{host}:{int(port)}"


def _get_agent_ui_bootstrap() -> dict:
    """Return the current settings that must be visible on the first paint."""
    return {
        "runtime": {
            "host":         get_active_host(),
            "model":        get_active_model(),
            "system_one_model": get_active_system_one_model(),
            "num_ctx":      get_active_num_ctx(),
            "max_predict":  get_active_max_predict(),
            "sampling":     get_ollama_sampling_config(),
            "offload_mode": get_ollama_offload_mode(),
            "sandbox":      get_sandbox_enabled(),
            "webskills":    get_web_skills_enabled(),
        },
    }


register_static_routes(
    app,
    web_dir=_WEB_DIR,
    ui_elements_assets=_UI_ELEMENTS_ASSETS,
    get_korechat_base_url=_get_korechat_base_url,
    get_ui_bootstrap=_get_agent_ui_bootstrap,
)


register_status_routes(
    app,
    get_active_host=get_active_host,
    get_active_model=get_active_model,
    get_active_system_one_model=get_active_system_one_model,
    get_active_num_ctx=get_active_num_ctx,
    get_active_max_predict=get_active_max_predict,
    get_ollama_sampling_config=get_ollama_sampling_config,
    get_ollama_offload_mode=get_ollama_offload_mode,
    is_llm_running=is_llm_running,
    get_sandbox_enabled=get_sandbox_enabled,
    get_web_skills_enabled=get_web_skills_enabled,
    get_ollama_ps_rows=get_ollama_ps_rows,
    get_startup_state=get_startup_state_snapshot,
    get_version_text=get_suite_version,
)


@app.get("/api/completions")
@app.get("/completions", include_in_schema=False)
def get_completions():
    sessions = []
    try:
        kc_sessions = _session_service.kc_get("/api/conversations?channel_type=webchat&limit=500") or []
        if isinstance(kc_sessions, list):
            for item in kc_sessions:
                external_id = str(item.get("external_id") or "")
                if not external_id.startswith("webchat_"):
                    continue
                name = (item.get("subject") or "").strip() or external_id.removeprefix("webchat_")
                if name and name not in sessions:
                    sessions.append(name)
    except HTTPException:
        pass

    try:
        models = list_ollama_models(start_if_needed=False)
    except Exception:
        models = []
    return {
        "sessions": sessions,
        "models": models,
    }


@app.get("/api/settings/sandbox")
@app.get("/settings/sandbox", include_in_schema=False)
def settings_sandbox_get():
    return {"sandbox": get_sandbox_enabled(), "scope": "service"}


@app.post("/api/settings/sandbox")
@app.post("/settings/sandbox", include_in_schema=False)
def settings_sandbox_post(enabled: bool):
    set_sandbox_enabled(enabled)
    return {"sandbox": get_sandbox_enabled(), "scope": "service"}


@app.get("/api/settings/webskills")
@app.get("/settings/webskills", include_in_schema=False)
def settings_webskills_get():
    return {"webskills": get_web_skills_enabled(), "scope": "service"}


@app.post("/api/settings/webskills")
@app.post("/settings/webskills", include_in_schema=False)
def settings_webskills_post(enabled: bool):
    set_web_skills_enabled(enabled)
    if not enabled:
        current = get_selected_tools()
        filtered = [name for name in current if name not in WEB_TOOL_NAMES]
        if filtered != current:
            set_selected_tools(filtered)
    return {"webskills": get_web_skills_enabled(), "scope": "service"}


_session_service = SessionService(
    compact_fill_pct=_COMPACT_FILL_PCT,
    kc_client=_kc_client,
    conversation_history_cls=ConversationHistory,
    session_context_cls=SessionContext,
    hydrate_working_data=hydrate_working_data,
    working_data_clear=working_data_clear,
    working_data_save=working_data_save,
    build_persisted_working_data_payload=build_persisted_working_data_payload,
    request_stop=request_stop,
    task_queue=task_queue,
    run_event_queues=get_run_event_queues(),
    run_queues_lock=get_run_queues_lock(),
    queue_run_event=queue_run_event,
    finish_run_event_queue=finish_run_event_queue,
)


persistent_tasks = TaskStore(get_controldata_dir() / "koreagent", get_user_data_dir())
register_task_routes(app, persistent_tasks, _WEB_DIR, queue=task_queue)


def run_task_step(task):
    return agent_step(
        task, _session_service, _get_config(),
        get_startup_state_snapshot()["dependencies"].get("llm", {}),
        orchestrate_prompt, lambda: SessionLogger(create_log_file_path(log_dir=_LOG_DIR)),
        review_call=call_llm_chat,
    )


_skills_routes = register_skills_routes(
    app,
    config_getter=_get_config,
    workspace_root=_WORKSPACE_ROOT,
    get_web_skills_enabled=get_web_skills_enabled,
    filter_web_skills=_filter_web_skills,
    build_tool_definitions=build_tool_definitions,
    get_selected_tools=get_selected_tools,
    always_on_tool_names=ALWAYS_ON_TOOL_NAMES,
    skill_manager=skill_manager,
    build_catalog_gates=build_catalog_gates,
    execute_tool_call=execute_tool_call,
)

skills_catalog_get = _skills_routes["skills_catalog_get"]
skills_source_get  = _skills_routes["skills_source_get"]
skills_invoke_post = _skills_routes["skills_invoke_post"]


register_work_packet_routes(
    app,
    call_llm_chat=call_llm_chat,
    get_active_model=get_active_model,
    get_active_num_ctx=get_active_num_ctx,
    call_system_one=call_system_one,
    get_active_system_one_model=get_active_system_one_model,
)


register_session_switch_routes(
    app,
    validate_session_id=_validate_session_id,
    set_pending_switch=_set_pending_switch,
)


register_queue_routes(
    app,
    task_queue=task_queue,
    queue_preview_limit=_QUEUE_PREVIEW_LIMIT,
    get_pending_switch=_pop_pending_switch,
)


register_input_history_routes(
    app,
    validate_session_id=_validate_session_id,
    session_service=_session_service,
    history_limit=20,
)


register_session_routes(
    app,
    config_getter=_get_config,
    validate_session_id=_validate_session_id,
    make_run_event_queue=make_run_event_queue,
    queue_run_event=queue_run_event,
    finish_run_event_queue=finish_run_event_queue,
    handle_stoprun_immediate=_session_service.handle_stoprun_immediate,
    load_session=_session_service.load_session,
    save_session=_session_service.save_session,
    create_session_context=_session_service.create_session_context,
    clear_session_working_data=working_data_clear,
    push_log_line=lambda line: push_log_line(line),
    run_queues=get_run_event_queues(),
    run_queues_lock=get_run_queues_lock(),
    sse=lambda data: _sse(data),
    delete_session_state=_session_service.delete_session_state,
    kc_save_turn=_session_service.kc_save_turn,
    get_session_turns=_session_service.get_session_turns,
    get_session_conversation=_session_service.kc_get_conversation_for_session,
    ensure_session_conversation=_session_service.kc_ensure_conversation,
    kc_submit_prompt=_session_service.kc_submit_prompt,
    kc_get_messages=lambda conversation_id, inbound_id: _session_service.kc_get(
        f"/conversations/{conversation_id}/messages?direction=outbound&after_id={inbound_id}&reply_to={inbound_id}&limit=1", timeout=30
    ) or [],
    kc_set_session_name=_session_service.kc_set_session_name,
    kc_clear_session_history=_session_service.kc_clear_session_history,
)


_load_session = _session_service.load_session
_save_session = _session_service.save_session
_create_session_context = _session_service.create_session_context


def push_log_line(line: str) -> None:
    _push_log_line(line, latest_log_path_getter=get_latest_log_path)


def _kc_get(path: str):
    return _session_service.kc_get(path)


def _kc_patch(path: str, payload: dict):
    return _session_service.kc_patch(path, payload)


def _kc_delete(path: str) -> None:
    return _session_service.kc_delete(path)


def _kc_conversation_id_for_session(session_id: str) -> int | None:
    return _session_service.kc_conversation_id_for_session(session_id)


def _kc_get_conversation_for_session(session_id: str) -> dict | None:
    conv_id = _kc_conversation_id_for_session(session_id)
    if conv_id is not None:
        result = _kc_get(f"/conversations/{conv_id}")
        return result if isinstance(result, dict) else None
    return _session_service.kc_get_conversation_for_session(session_id)


def _delete_session_state(session_id: str) -> None:
    working_data_clear(session_id)
    clear_session_tools_active(session_id)
    conv = _kc_get_conversation_for_session(session_id)
    if conv is not None:
        _kc_delete(f"/conversations/{conv['id']}")


@app.post("/api/conversations/{conversation_id}/workspace/clear")
def clear_conversation_workspace(conversation_id: int):
    """Reset run-scoped working data and accumulated KoreChat conversation context."""
    conversation = _kc_get(f"/conversations/{conversation_id}")
    if not isinstance(conversation, dict):
        raise HTTPException(status_code=404, detail="Conversation not found")
    session_id     = f"kc_conv_{conversation_id}"
    working_data_result = working_data_clear(session_id)
    clear_session_tools_active(session_id)
    _kc_delete(f"/conversations/{conversation_id}/history")
    _kc_patch(f"/conversations/{conversation_id}", {"working_data": {}, "tools_active": []})
    return {
        "conversation_id": conversation_id,
        "working_data":    working_data_result,
        "tools_active":    "cleared",
        "history":         "cleared",
    }


register_log_routes(
    app,
    log_dir=_LOG_DIR,
    shutdown_event_getter=get_shutdown_event,
    log_poll_secs=_LOG_POLL_SECS,
    sse=lambda data: _sse(data),
    set_latest_log_path=_set_latest_log_path,
    get_latest_log_file=lambda: _get_latest_log_file(_LOG_DIR),
    get_log_backfill=lambda: _get_log_backfill(log_dir=_LOG_DIR, tail_lines=_LOG_TAIL_LINES, set_latest_log_path=_set_latest_log_path),
    log_subscribers=get_log_subscribers(),
    log_subscribers_lock=get_log_subscribers_lock(),
)


register_korechat_proxy_routes(
    app,
    validate_session_id=_validate_session_id,
    kc_get_async=_session_service.kc_get_async,
    kc_post_async=_session_service.kc_post_async,
)
