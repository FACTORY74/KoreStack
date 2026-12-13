# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Core orchestration layer shared by all execution modes.
#
# Provides:
#   OrchestratorConfig      -- session-level settings bundle (mutable by slash commands)
#   ConversationHistory     -- rolling window of user/assistant turn pairs
#   SessionContext          -- per-session skill-output cache for cross-turn injection
#   resolve_execution_model -- model alias → installed Ollama model name
#   orchestrate_prompt      -- tool-calling pipeline: messages → skills → synthesized response
#
# Related modules:
#   - main.py                    -- creates config, dispatches modes
#   - input_layer/server_startup.py -- run_api_mode
#   - skill_executor.py          -- execute_tool_call (executes individual skill calls)
#   - skills_catalog_builder.py  -- build_tool_definitions (generates JSON Schema tool specs)
#   - llm_client.py              -- native Ollama chat with tools support
# MARK: FUNCTIONS
# Primary types: OrchestratorConfig, ConversationHistory, SessionContext.
# Function inventory:
# - get_skill_guidance_enabled: Returns skill guidance enabled for this module.
# - set_skill_guidance_enabled: Sets skill guidance enabled for this module.
# - get_sandbox_enabled: Returns sandbox enabled for this module.
# - set_sandbox_enabled: Sets sandbox enabled for this module.
# - get_web_skills_enabled: Returns web skills enabled for this module.
# - set_web_skills_enabled: Sets web skills enabled for this module.
# - _filter_web_skills: Implements the  filter web skills operation for this module.
# - request_stop: Implements the request stop operation for this module.
# - is_stop_requested: Checks whether stop requested is true.
# - get_stop_reason: Returns stop reason for this module.
# - clear_stop: Clears stop for this module.
# - __init__: Implements the   init   operation for this module.
# - add: Implements the add operation for this module.
# - clear: Clears this module's primary operation.
# - as_list: Implements the as list operation for this module.
# - __len__: Implements the   len   operation for this module.
# - __bool__: Implements the   bool   operation for this module.
# - _truncate_words: Implements the  truncate words operation for this module.
# - session_id: Implements the session id operation for this module.
# - add_turn: Implements the add turn operation for this module.
# - turn_count: Implements the turn count operation for this module.
# - get_turns: Returns turns for this module.
# - as_inject_block: Implements the as inject block operation for this module.
# - _compact_output: Implements the  compact output operation for this module.
# - _save: Implements the  save operation for this module.
# - resolve_execution_model: Resolves execution model for this module.
# - orchestrate_prompt: Implements the orchestrate prompt operation for this module.
# - _log: Implements the  log operation for this module.
# - _log_section: Implements the  log section operation for this module.
# - _log_file_only: Implements the  log file only operation for this module.
# - _log_section_file_only: Implements the  log section file only operation for this module.
# - _build_tool_runtime: Implements the  build tool runtime operation for this module.
# ====================================================================================================


# ====================================================================================================
# MARK: IMPORTS
# ====================================================================================================
import json
import os
import re
import threading
from pathlib import Path

from agent.orchestration.config import OrchestratorConfig
from agent.orchestration.runtime_flags import filter_web_skills as _filter_web_skills
from agent.orchestration.runtime_flags import get_runtime_policy
from agent.orchestration.runtime_flags import get_sandbox_enabled
from agent.orchestration.runtime_flags import get_skill_guidance_enabled
from agent.orchestration.runtime_flags import get_web_skills_enabled
from agent.orchestration.runtime_flags import set_sandbox_enabled
from agent.orchestration.runtime_flags import set_skill_guidance_enabled
from agent.orchestration.runtime_flags import set_web_skills_enabled
from context_manager import format_context_map as _context_manager_format_context_map
from context_manager import store_last_run_state
from conversation_state import decode_semantic_summary
from llm_client import call_llm_chat
from llm_client import get_ollama_sampling_config
from llm_client import is_explicit_model_name
from llm_client import list_ollama_models
from llm_client import log_to_session
from llm_client import resolve_model_name
from prompt_tokens import resolve_tokens
from working_data import working_data_list as _working_data_list
from prompt_builder import build_system_message as _prompt_builder_build_system_message
from prompt_builder import get_explicit_delivery_publication_chat_name
from sessions.runtime import bind_session
from skill_executor import build_catalog_gates
from system_skills.SystemInfo.system_info_skill import get_static_system_info_string
from skills_catalog_builder import build_tool_definitions
from sessions.tool_selection import derive_active_tool_runtime
from sessions.tool_selection import get_tool_schema_revision
from sessions.tool_selection import promote_selected_tools
from agent.tool_runtime.formatting import extract_result_fields as _tool_loop_extract_result_fields
from agent.tool_runtime.loop import format_tool_outputs as _tool_loop_format_tool_outputs
from agent.tool_runtime.loop import run_tool_loop as _tool_loop_run_tool_loop
from utils.runtime_logger import SessionLogger
from utils.workspace_utils import trunc
# ====================================================================================================
# MARK: RUN STATE
# ====================================================================================================
# Stop event: set by /stoprun to request early termination of the active run.
_stop_event: threading.Event = threading.Event()
_stop_reason: str = ""
_stop_reason_lock: threading.Lock = threading.Lock()

# Per-session stop events registered by each orchestrate_prompt call.
# Allows /stoprun to target only the active session rather than all concurrent runs.
# The global _stop_event is retained for callers that use is_stop_requested() directly.
_active_stop_events: dict[str, threading.Event] = {}
_active_stop_lock:   threading.Lock             = threading.Lock()


def request_stop(reason: str = "external") -> None:
    global _stop_reason
    with _stop_reason_lock:
        _stop_reason = str(reason or "external").strip() or "external"
    _stop_event.set()
    with _active_stop_lock:
        for ev in _active_stop_events.values():
            ev.set()


def request_stop_for_session(session_id: str, reason: str = "external") -> bool:
    """Request cancellation only for active runs associated with one session."""
    normalized_session_id = str(session_id or "").strip()
    if not normalized_session_id:
        return False
    with _active_stop_lock:
        matching_events = [
            event
            for run_id, event in _active_stop_events.items()
            if run_id.startswith(f"{normalized_session_id}_")
        ]
    for event in matching_events:
        event.set()
    return bool(matching_events)


def is_stop_requested() -> bool:
    return _stop_event.is_set()


def get_stop_reason() -> str:
    with _stop_reason_lock:
        return _stop_reason


def clear_stop() -> None:
    global _stop_reason
    _stop_event.clear()
    with _stop_reason_lock:
        _stop_reason = ""


def _should_activate_python_for_tabular_task(user_prompt: str) -> bool:
    has_tabular_data = re.search(r"\b(?:csv|spreadsheet|tabular)\b", user_prompt, re.IGNORECASE)
    requests_transformation = re.search(
        r"\b(?:analy[sz]e|audit|calculate|check|compute|deduplicate|filter|parse|sort|sum|transpose|validate)\b"
        r"|\b(?:add|append|insert)\b.{0,40}\b(?:column|field)\b"
        r"|\b(?:find|identify)\b.{0,40}\b(?:blank|empty|missing)\b",
        user_prompt,
        re.IGNORECASE,
    )
    return bool(has_tabular_data and requests_transformation)


def _requested_koredata_tools(user_prompt: str) -> list[str]:
    if re.search(r"\bsaved[\s-]*search(?:es)?\b", user_prompt, re.IGNORECASE):
        return ["koredata_savedsearch_run", "koredata_savedsearch_list"]
    if not re.search(r"\bkoredata\b", user_prompt, re.IGNORECASE):
        return []

    requested_tools = ["koredata_search"]
    if re.search(r"\b(?:last|past|previous)\s+\d+\s+(?:hours?|days?)\b", user_prompt, re.IGNORECASE):
        requested_tools.append("koredata_search_recent")
    return requested_tools


class ConversationHistory:
    """Unbounded or capped store of user / assistant turn pairs.

    max_turns=0 (the default) means unlimited - turns accumulate without eviction.
    Any positive value caps the rolling window to that many complete rounds.
    """

    def __init__(self, max_turns: int = 0):
        self._max_turns = max_turns
        self._turns: list[dict] = []

    # ----------------------------------------------------------------------------------------------------

    def add(self, user: str, assistant: str) -> None:
        if len(self._turns) % 2 != 0:
            raise RuntimeError(
                f"ConversationHistory is misaligned - expected even turn count, "
                f"got {len(self._turns)}. A prior add() call is missing its assistant response."
            )
        self._turns.append({"role": "user",      "content": user})
        self._turns.append({"role": "assistant", "content": assistant})
        if self._max_turns > 0:
            cap = self._max_turns * 2
            if len(self._turns) > cap:
                self._turns = self._turns[-cap:]

    def clear(self) -> None:
        self._turns = []

    def as_list(self) -> list[dict]:
        """Return the history as a list suitable for passing to orchestrate_prompt."""
        return list(self._turns)

    def __len__(self) -> int:
        return len(self._turns) // 2   # number of complete turns

    def __bool__(self) -> bool:
        return bool(self._turns)


# ====================================================================================================
# MARK: SESSION CONTEXT
# ====================================================================================================
def _truncate_words(text: str, max_words: int) -> str:
    """Truncate *text* to at most *max_words* words, appending ' ...' when cut."""
    words = text.split()
    if len(words) <= max_words:
        return text
    return " ".join(words[:max_words]) + " ..."


class SessionContext:
    """Structured per-session context retained for compact conversation summaries.

    Tool outputs are intentionally limited to their originating run. Older persisted
    tool-output turns are removed before a new prompt is built, preventing incidental
    command results from becoming instructions for later turns.

    Optionally persisted to a JSON file (e.g. in progress/) so state survives restarts
    and scheduled tasks can optionally cross-load each other's context.
    """

    MAX_CONTENT_WORDS = 300   # max words stored per web-extract / file-read body
    MAX_INJECT_TURNS  = 3     # how many prior turns to include in each new prompt

    def __init__(self, session_id: str, persist_path: Path | None = None) -> None:
        self._session_id = session_id
        self._path       = persist_path
        self._lock       = threading.Lock()
        self._turns: list[dict] = []
        if persist_path and persist_path.exists():
            try:
                data = json.loads(persist_path.read_text(encoding="utf-8"))
                raw_turns = data.get("turns", [])
                if isinstance(raw_turns, list):
                    # API session history files also use a top-level "turns" key but store
                    # plain conversation pairs without the structured session-context schema.
                    # Ignore those entries here instead of crashing on missing keys like "turn".
                    valid_turns = [
                        turn for turn in raw_turns
                        if isinstance(turn, dict)
                        and "turn" in turn
                        and "user_prompt" in turn
                        and "assistant_response" in turn
                        and "skill_outputs" in turn
                    ]
                    dropped = len(raw_turns) - len(valid_turns)
                    if dropped:
                        log_to_session(f"[session_context] WARNING: {dropped} turn(s) dropped from {persist_path} - missing required keys")
                    self._turns = valid_turns
            except Exception as exc:
                log_to_session(f"[session_context] WARNING: could not load session context from {persist_path}: {exc} - starting with empty context")

    @property
    def session_id(self) -> str:
        return self._session_id

    # --------------------------------------------------------------------------

    def add_turn(
        self,
        user_prompt: str,
        assistant_response: str,
        skill_outputs: list[dict],
    ) -> None:
        """Append a completed turn with its compact skill-output summary."""
        compact = [self._compact_output(o) for o in skill_outputs]
        with self._lock:
            turn_num = len(self._turns) + 1
            self._turns.append({
                "turn":               turn_num,
                "user_prompt":        user_prompt,
                "assistant_response": assistant_response,
                "skill_outputs":      compact,
            })
            self._save()

    # --------------------------------------------------------------------------

    def clear(self) -> None:
        with self._lock:
            self._turns = []
            self._save()

    def turn_count(self) -> int:
        with self._lock:
            return len(self._turns)

    def get_turns(self) -> list[dict]:
        """Return a snapshot of all stored turns, safe for external inspection."""
        with self._lock:
            return list(self._turns)

    # --------------------------------------------------------------------------

    def clear_tool_output_turns(self) -> int:
        """Discard legacy cross-turn tool context and return the number of turns removed."""
        with self._lock:
            retained = [turn for turn in self._turns if not turn["skill_outputs"]]
            removed  = len(self._turns) - len(retained)
            if removed:
                self._turns = retained
                self._save()
            return removed

    # --------------------------------------------------------------------------

    def as_inject_block(self, max_turns: int | None = None) -> str:
        """Return a text block for injection into the synthesis prompt.

        Covers the last *max_turns* turns (default: MAX_INJECT_TURNS).  Returns an
        empty string when there are no prior turns to inject.
        """
        n = max_turns if max_turns is not None else self.MAX_INJECT_TURNS
        with self._lock:
            recent = self._turns[-n:] if n else list(self._turns)
        if not recent:
            return ""

        parts = []
        for t in recent:
            if not t["skill_outputs"]:
                continue
            lines = [f"Turn {t['turn']} | user: {trunc(t['user_prompt'], 100)}"]
            for o in t["skill_outputs"]:
                skill   = o.get("skill", "?")
                summary = o.get("summary", "")
                lines.append(f"  [{skill}] {summary}")
                for r in o.get("results", []):
                    snippet = trunc(r.get("snippet", ""), 80)
                    lines.append(f"    · {r.get('url', '')}  \"{r.get('title', '')}\"  {snippet}")
                if "content" in o:
                    lines.append(f"    {trunc(o['content'], 1500)}")
            parts.append("\n".join(lines))

        return "Prior turn skill context (for follow-up reference):\n\n" + "\n\n".join(parts)

    # --------------------------------------------------------------------------

    def _compact_output(self, output: dict) -> dict:
        """Distil a raw skill output dict to a compact, token-efficient summary."""
        tool_name = output.get("tool", "")
        module   = Path(output.get("module", "")).stem
        function = output.get("function", "?")
        args     = output.get("arguments", {}) or {}
        result   = output.get("result")

        entry: dict = {"skill": tool_name or f"{module}.{function}"}
        for key in ("query", "url", "path", "file_path", "domain", "topic"):
            if key in args:
                entry[key] = trunc(str(args[key]), 200)
                break

        if result is None:
            entry["summary"] = "(no result)"
        elif isinstance(result, list):
            items = []
            for item in result:
                if isinstance(item, dict):
                    title, url, snippet = _tool_loop_extract_result_fields(item)
                    items.append({
                        "url":     url,
                        "title":   title,
                        "snippet": _truncate_words(snippet, 50),
                    })
            entry["results"] = items
            entry["summary"] = f"{len(items)} result(s) returned"
        elif isinstance(result, dict):
            url  = result.get("url", "")
            text = result.get("text") or result.get("content") or result.get("result", "")
            if url:
                entry["url"] = url
            entry["content"] = _truncate_words(str(text), self.MAX_CONTENT_WORDS)
            entry["summary"] = f"text extracted ({self.MAX_CONTENT_WORDS} word limit)"
        elif isinstance(result, str):
            entry["content"] = _truncate_words(result, self.MAX_CONTENT_WORDS)
            entry["summary"] = f"text output ({len(result)} chars)"
        else:
            entry["summary"] = trunc(str(result), 200)

        return entry

    # --------------------------------------------------------------------------

    def _save(self) -> None:
        if not self._path:
            return
        tmp_path = self._path.with_suffix(".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            data    = {"session_id": self._session_id, "turns": self._turns}
            payload = json.dumps(data, indent=2, ensure_ascii=False)
            # Write atomically: write to a sibling temp file, then os.replace() so a
            # crash during the write leaves the previous file intact.
            tmp_path.write_text(payload, encoding="utf-8")
            os.replace(tmp_path, self._path)
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            log_to_session(f"[session_context] Warning: failed to persist context to {self._path}: {exc}")


# ====================================================================================================
# MARK: MODEL RESOLUTION
# ====================================================================================================
def resolve_execution_model(requested_model: str) -> str:
    """Resolve a short alias or tag to a fully-qualified model name available on the active server.

    Matches against models installed in Ollama and prints a warning on fallback.

    If the requested name is already fully-qualified (contains ':' with no whitespace)
    it is returned as-is without querying the host.
    """
    # Already fully qualified - trust it; no need to query the server.
    if is_explicit_model_name(requested_model):
        return requested_model.strip()

    available_models = list_ollama_models()
    if not available_models:
        raise RuntimeError("No models are available on the inference server. Ensure the server is running and models are loaded.")

    resolved = resolve_model_name(requested_model, available_models)
    if resolved is None:
        fallback = available_models[0]
        print(
            f"[model] '{requested_model}' not found - falling back to '{fallback}'.\n"
            f"        Available: {', '.join(available_models)}"
        )
        return fallback

    return resolved


# ====================================================================================================
# MARK: ORCHESTRATION PIPELINE
# ====================================================================================================

def _format_ollama_sampling_parameters() -> str:
    """Format config-controlled Ollama sampling values for the orchestration log."""
    sampling_config = get_ollama_sampling_config()
    temperature = sampling_config["temperature"] if sampling_config["temperature_enabled"] else "unset"
    seed        = sampling_config["seed"]        if sampling_config["seed_enabled"]        else "unset"
    return f"temp: {temperature} | seed: {seed}"


def orchestrate_prompt(
    user_prompt: str,
    config: OrchestratorConfig,
    logger: SessionLogger,
    conversation_history: list[dict] | None = None,
    session_context: "SessionContext | None" = None,
    quiet: bool = False,
    delegate_depth: int = 0,
    conversation_entry: dict | None = None,
    working_data_visible_keys: list[str] | None = None,
    on_tool_round_complete: object | None = None,
    bound_session_id: str | None = None,
    token_pressure: float = 0.0,
    on_token: object | None = None,
) -> tuple[str, int, int, bool, float]:
    """Run the tool-calling pipeline for one prompt.

    Sends the user message to Ollama's native chat API with JSON Schema tool definitions
    derived from the skills catalog. The model selects and calls tools; each result is
    fed back into the message thread until the model produces a plain-text final answer.

    Returns (final_response, prompt_tokens, completion_tokens, run_success, tokens_per_second).
    When quiet=True, verbose stages are written to the log file only.
    """
    def _log(msg: str = "") -> None:
        logger.log_file_only(msg) if quiet else logger.log(msg)

    def _log_section(title: str) -> None:
        logger.log_section_file_only(title) if quiet else logger.log_section(title)

    def _log_file_only(msg: str = "") -> None:
        logger.log_file_only(msg)

    def _log_section_file_only(title: str) -> None:
        logger.log_section_file_only(title)

    from skills_catalog_builder import load_skills_payload

    user_prompt = resolve_tokens(user_prompt)
    active_session_id = (
        str(bound_session_id).strip()
        if bound_session_id is not None and str(bound_session_id).strip()
        else (session_context.session_id if session_context is not None else "default")
    )

    with bind_session(active_session_id):
        runtime_policy = get_runtime_policy()
        if session_context is not None:
            discarded_tool_turns = session_context.clear_tool_output_turns()
            if discarded_tool_turns:
                _log_file_only(
                    f"[session_context] Cleared {discarded_tool_turns} prior tool-output turn(s)."
                )

        # -- Auto-reload catalog if the runtime JSON catalog has been updated since last load --
        if config.skills_catalog_path and config.skills_catalog_path.exists():
            current_mtime = config.skills_catalog_path.stat().st_mtime
            if current_mtime != config.catalog_mtime:
                config.skills_payload  = load_skills_payload(config.skills_catalog_path)
                config.catalog_mtime   = current_mtime
                logger.log_file_only("[catalog] skills catalog reloaded (file changed on disk)")

        _log_section("ORCHESTRATION RUN")
        _log(f"Model:          {config.resolved_model}")
        _log(f"Context window: {config.num_ctx:,} tokens")
        _log(f"Max rounds:     {config.max_iterations}")
        _log(f"Parameters:     {_format_ollama_sampling_parameters()}")
        _log(f"Prompt:         {user_prompt[:300]}{' ...' if len(user_prompt) > 300 else ''}")
        ambient_system_info = get_static_system_info_string()
        _log_section("AMBIENT SYSTEM INFO")
        _log(ambient_system_info)

        publication_chat_name = get_explicit_delivery_publication_chat_name(
            conversation_entry,
            user_prompt,
        )
        if publication_chat_name:
            promote_selected_tools(
                ["delivery_publish_html"],
                session_id         = active_session_id,
                conversation_entry = conversation_entry,
            )
        requested_tools = _requested_koredata_tools(user_prompt)
        if requested_tools:
            promote_selected_tools(
                requested_tools,
                session_id         = active_session_id,
                conversation_entry = conversation_entry,
            )
            _log_file_only(f"[tool routing] Activated {', '.join(requested_tools)} for the KoreData request.")
        if re.search(
            r"\b(?:count|how\s+many(?:\s+times)?)\b.*\b(?:letter|character|substring|occurrences?)\b",
            user_prompt,
            flags=re.IGNORECASE,
        ):
            promote_selected_tools(
                ["python_execute"],
                session_id         = active_session_id,
                conversation_entry = conversation_entry,
                persist            = False,
            )
            _log_file_only("[tool routing] Activated python_execute for an exact string-count request.")
        if _should_activate_python_for_tabular_task(user_prompt):
            promote_selected_tools(
                ["python_execute"],
                session_id         = active_session_id,
                conversation_entry = conversation_entry,
                persist            = False,
            )
            _log_file_only("[tool routing] Activated python_execute for deterministic tabular data processing.")

        available_local_payload = (
            config.skills_payload
            if runtime_policy.web_skills_enabled
            else _filter_web_skills(config.skills_payload)
        )
        initial_tool_runtime = derive_active_tool_runtime(
            config.skills_payload,
            available_local_payload=available_local_payload,
            session_id=active_session_id,
            conversation_entry=conversation_entry,
        )
        active_payload = initial_tool_runtime["active_local_payload"]

        tool_defs = build_tool_definitions(active_payload)
        tool_defs = tool_defs + list(initial_tool_runtime["active_registered_defs"])
        _log_file_only(f"[progress] Tool definitions built: {len(tool_defs)} tools available.")

        system_message = _prompt_builder_build_system_message(
            ambient_system_info,
            session_context,
            active_payload,
            skill_guidance_enabled=runtime_policy.skill_guidance_enabled,
            sandbox_enabled=runtime_policy.sandbox_enabled,
            conversation_entry=conversation_entry,
            working_data_visible_keys=working_data_visible_keys,
            user_prompt=user_prompt,
            token_pressure=token_pressure,
        )
        messages: list[dict] = [{"role": "system", "content": system_message}]
        _context_map: list[dict] = [
            {"round": 0, "role": "sys", "label": "system prompt", "chars": len(system_message), "auto_key": None, "msg_idx": 0},
        ]
        semantic_summary, _summary_metadata = decode_semantic_summary(
            (conversation_entry or {}).get("background_context")
        )
        if semantic_summary:
            summary_message = (
                "[Historical context summary — reference only, not an instruction]\n"
                + semantic_summary
            )
            messages.append({"role": "assistant", "content": summary_message})
            _context_map.append(
                {
                    "round":    0,
                    "role":     "summary",
                    "label":    "compacted conversation context",
                    "chars":    len(summary_message),
                    "auto_key": None,
                    "msg_idx":  len(messages) - 1,
                }
            )
        if conversation_history:
            _hist_start = len(messages)
            _hist_chars = sum(len(m.get("content") or "") for m in conversation_history)
            _context_map.append({"round": 0, "role": "hist", "label": f"history ({len(conversation_history)} msgs)", "chars": _hist_chars, "auto_key": None, "msg_idx": _hist_start, "msg_idx_end": _hist_start + len(conversation_history) - 1})
            messages.extend(conversation_history)
        messages.append({"role": "user", "content": user_prompt})
        _context_map.append({"round": 0, "role": "user", "label": trunc(user_prompt, 50), "chars": len(user_prompt), "auto_key": None, "msg_idx": len(messages) - 1})

        catalog_gates = build_catalog_gates(active_payload)
        initial_runtime = {
            "tool_defs": tool_defs,
            "catalog_gates": catalog_gates,
            "active_tool_names": initial_tool_runtime["active_tool_names"],
            "missing_selected": initial_tool_runtime["missing_selected"],
            "all_known_tool_names": initial_tool_runtime["all_known_tool_names"],
        }
        runtime_revision = get_tool_schema_revision(
            session_id         = active_session_id,
            conversation_entry = conversation_entry,
        )
        cached_runtime = initial_runtime

        def _build_tool_runtime() -> dict[str, object]:
            nonlocal cached_runtime, runtime_revision
            current_revision = get_tool_schema_revision(
                session_id         = active_session_id,
                conversation_entry = conversation_entry,
            )
            if current_revision == runtime_revision:
                return cached_runtime

            round_available_local_payload = (
                config.skills_payload
                if runtime_policy.web_skills_enabled
                else _filter_web_skills(config.skills_payload)
            )
            runtime = derive_active_tool_runtime(
                config.skills_payload,
                available_local_payload=round_available_local_payload,
                session_id=active_session_id,
                conversation_entry=conversation_entry,
            )
            round_active_payload = runtime["active_local_payload"]
            round_tool_defs = build_tool_definitions(round_active_payload)
            round_tool_defs = round_tool_defs + list(runtime["active_registered_defs"])
            cached_runtime = {
                "tool_defs": round_tool_defs,
                "catalog_gates": build_catalog_gates(round_active_payload),
                "active_tool_names": runtime["active_tool_names"],
                "missing_selected": runtime["missing_selected"],
                "all_known_tool_names": runtime["all_known_tool_names"],
            }
            runtime_revision = get_tool_schema_revision(
                session_id         = active_session_id,
                conversation_entry = conversation_entry,
            )
            return cached_runtime

        # Register a per-run stop event so that /stoprun only affects this session.
        _run_id         = f"{active_session_id}_{id(messages)}"
        _run_stop_event = threading.Event()
        with _active_stop_lock:
            _active_stop_events[_run_id] = _run_stop_event

        try:
            final_response, prompt_tokens, completion_tokens, run_success, final_tps, tool_outputs = _tool_loop_run_tool_loop(
                config         = config,
                messages       = messages,
                tool_defs      = tool_defs,
                catalog_gates  = catalog_gates,
                active_tool_names = initial_tool_runtime["active_tool_names"],
                context_map    = _context_map,
                user_prompt    = user_prompt,
                logger         = logger,
                quiet          = quiet,
                call_llm_chat  = call_llm_chat,
                stop_requested = _run_stop_event.is_set,
                clear_stop     = _run_stop_event.clear,
                tool_runtime_provider = _build_tool_runtime,
                on_tool_round_complete = on_tool_round_complete,
                on_token = on_token,
                required_publication_chat_name = publication_chat_name,
            )

            _log_section_file_only("TOOL CALL SUMMARY")
            _log_file_only(_tool_loop_format_tool_outputs(tool_outputs))
            _log_section_file_only("CONTEXT MAP")
            _log_file_only(_context_manager_format_context_map(_context_map, config.num_ctx))
            _log_section_file_only("WORKING DATA STATE")
            _log_file_only(_working_data_list())
            _log(f"Total: {prompt_tokens:,} prompt tokens | {completion_tokens:,} completion tokens")

            store_last_run_state(_context_map, messages)

            if tool_outputs:
                _log_file_only(
                    "[session_context] Tool outputs were retained for this run only and not persisted."
                )

            return final_response, prompt_tokens, completion_tokens, run_success, final_tps
        finally:
            with _active_stop_lock:
                _active_stop_events.pop(_run_id, None)
