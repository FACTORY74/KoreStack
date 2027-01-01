# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Runs the bounded model/tool loop: validates tool requests, dispatches allow-listed calls, stores
# large results as Working Data, tracks recovery attempts, and returns the final conversation state.
#
# Public API:
#   - run_tool_loop() -- executes one bounded tool-calling round sequence for orchestration.
#
# The private helpers construct safe Working Data references and identify textual attempts to bypass
# native tool calling. Formatting and recovery policy live in sibling modules.
# ====================================================================================================
"""Bounded LLM/tool execution with runtime validation and recovery."""


# ====================================================================================================
# MARK: IMPORTS
# ====================================================================================================

import json
import re
import time
import uuid

from agent.orchestration.context_window import choose_context_window
from agent.orchestration.planning import document_review
from agent.tool_runtime.formatting import build_fallback_answer
from agent.tool_runtime.formatting import format_tool_outputs
from agent.tool_runtime.formatting import format_candidate
from agent.tool_runtime.research_metrics import report_research
from agent.tool_runtime.retrieval import RetrievalAttempts
from agent.tool_runtime.guards import citation_problem
from system_skills.WorkingData.collections.service import run_full_text
from agent.tool_runtime.recovery import build_tool_recovery_message as _build_tool_recovery_message
from agent.tool_runtime.recovery import build_tool_recovery_reminder as _build_tool_recovery_reminder
from agent.tool_runtime.recovery import classify_tool_recovery as _classify_tool_recovery
from agent.tool_runtime.recovery import normalize_tool_request
from agent.tool_runtime.recovery import ToolRequestNormalizationError
from agent.orchestration.selection import check_array_limits
from agent.tool_runtime.recovery import tool_call_fingerprint
from context_manager import COMPACT_THRESHOLD
from context_manager import assess_compact
from prompt_builder import koredata_research_guidance
from working_data import auto_route_working_data_result
from working_data import working_data_save as working_data_auto_save
from working_data import working_data_pin
from working_data import working_data_unpin_all
from skill_executor import execute_tool_call, python_execution_requested
from task_operations import save_routed_collection
from tool_result import ToolCallResult
from utils.workspace_utils import trunc


# ====================================================================================================
# MARK: TOOL-LOOP LIMITS AND WORKING DATA MAPPING
# ====================================================================================================
# Cap for tool result content in messages; longer content is auto-saved to Working Data and truncated in the message with a reference note
TOOL_MSG_MAX_CHARS: int = 4096

# Tool results at or above this length are auto-saved to Working Data before being injected
# into the thread.  Keeping this low means more results are available for later retrieval
# even after their thread message is compacted.
TOOL_MSG_AUTO_WORKING_DATA_MIN: int = 200

_DATA_TOOL_SOURCE: dict[str, str] = {
    "koredata_savedsearch_run": "KoreData",
    "koredata_get_full_text": "KoreData",
    "koredata_get_scrape_chunk": "KoreScrape",
    "koredata_get_reference_article": "KoreReference",
    "koredata_get_feed_entry": "KoreFeed",
    "koredata_get_library_book": "KoreLibrary",
    "koredata_get_library_book_chunk": "KoreLibrary",
    "korelibrary_search": "KoreLibrary",
    "korelibrary_collection_review": "KoreLibrary",
    "koredata_get_rag_chunk": "KoreRAG",
    "lookup_wikipedia": "Wikipedia",
    "fetch_page_text": "WebFetch",
    "fetch_page_text_text": "WebFetch",
    "search_web": "WebSearch",
    "search_web_text": "WebSearch",
}

# ====================================================================================================
# MARK: WORKING DATA HELPERS (PRIVATE)
# ====================================================================================================
def _build_data_envelope(func_name: str, arguments: dict, result_content: str) -> str:
    """Prepend a compact structured header to results from known data-sourcing tools.

    The header gives the LLM clear provenance (source service, query, result count)
    without relying on it parsing the raw payload to infer context.
    Results from unknown/non-data tools are returned unchanged.
    """
    fn = func_name.lower()
    if fn.startswith("koredata_search"):
        source = "KoreData"
    else:
        source = _DATA_TOOL_SOURCE.get(fn)
    if source is None:
        return result_content

    query = (
        arguments.get("query")
        or arguments.get("q")
        or arguments.get("topic")
        or arguments.get("title")
        or arguments.get("url")
        or ""
    )
    query_part = f' | query: "{str(query)[:60]}"' if query else ""

    # Try to extract a result count from JSON payload.
    result_count_part = ""
    try:
        parsed = json.loads(result_content)
        if isinstance(parsed, list):
            result_count_part = f" | results: {len(parsed)}"
        elif isinstance(parsed, dict):
            results = parsed.get("results")
            if isinstance(results, list):
                result_count_part = f" | results: {len(results)}"
            elif "title" in parsed and "body" in parsed:
                word_count = parsed.get("word_count") or len((parsed.get("body") or "").split())
                result_count_part = f" | article: \"{str(parsed['title'])[:50]}\" | ~{word_count:,} words"
    except (json.JSONDecodeError, ValueError, TypeError):
        pass

    header = f"[SOURCE: {source}{query_part}{result_count_part}]\n"
    return header + result_content


_WORKING_DATA_KEY_SAFE_RE = re.compile(r"[^a-z0-9_]+")

def _safe_working_data_component(value: object, fallback: str = "x") -> str:
    cleaned = _WORKING_DATA_KEY_SAFE_RE.sub("_", str(value or "").strip().lower()).strip("_")
    return cleaned[:40] or fallback


def _derive_auto_working_data_key(func_name: str, arguments: dict, round_num: int, tool_ordinal: int) -> str:
    normalized_name = str(func_name or "").strip().lower()
    if normalized_name == "working_data_get":
        item_name = _safe_working_data_component(arguments.get("name"), "item")
        indices = arguments.get("indices")
        selector = "page"
        if isinstance(indices, list) and indices:
            int_indices = [index for index in indices if isinstance(index, int)]
            if int_indices:
                if len(int_indices) == 1:
                    selector = f"i{int_indices[0]}"
                else:
                    selector = f"i{int_indices[0]}_{int_indices[-1]}_{len(int_indices)}"
            else:
                selector = "indices"
        else:
            offset = max(0, int(arguments.get("offset") or 0)) if str(arguments.get("offset") or "").strip() else 0
            limit = arguments.get("limit") or arguments.get("max_records") or 20
            try:
                limit = max(0, int(limit)) or 20
            except (TypeError, ValueError):
                limit = 20
            selector = f"o{offset}_l{limit}"
        fields = arguments.get("fields")
        if isinstance(fields, list) and fields:
            field_fragment = "_".join(_safe_working_data_component(field) for field in fields[:3])
            if field_fragment:
                selector += f"_f{field_fragment}"
        return f"_working_data_get_{item_name}_{selector}"

    safe_name = normalized_name[:24]
    return f"_wd_r{round_num}_{tool_ordinal}_{safe_name}_{uuid.uuid4().hex[:16]}"


# ====================================================================================================
# MARK: BOUNDED TOOL EXECUTION (PUBLIC)
# ====================================================================================================
def run_tool_loop(
    *,
    config,
    messages: list[dict],
    tool_defs: list[dict],
    catalog_gates: dict,
    active_tool_names: set[str] | None = None,
    context_map: list[dict],
    user_prompt: str,
    logger,
    quiet: bool,
    call_llm_chat,
    stop_requested,
    clear_stop,
    tool_runtime_provider: object | None = None,
    on_tool_round_complete: object | None = None,
    on_token: object | None = None,
    required_publication_chat_name: str = "",
    scheduled_binding: str = "",
    plan: dict | None = None,
    selection=None,
    decisions=None,
    started_at: float | None = None,
    original_request: str | None = None,
) -> tuple[str, int, int, bool, float, list[ToolCallResult]]:
    def _log(message: str = "") -> None:
        logger.log_file_only(message) if quiet else logger.log(message)

    def _log_section(title: str) -> None:
        logger.log_section_file_only(title) if quiet else logger.log_section(title)

    def _log_file_only(message: str = "") -> None:
        logger.log_file_only(message)

    started = started_at or time.monotonic()
    attempts = RetrievalAttempts()
    if original_request is None:
        original_request = user_prompt
    if not python_execution_requested(original_request):
        attempts.blocked.add("python_execute")
    review_count = 0
    missing_operation_reminded = False
    reviewed = False
    # Keep two rounds for a tool-assisted correction within the configured budget.
    draft_round = config.max_iterations - 2 if decisions and config.max_iterations >= 6 else None
    last_call_id = None
    tool_outputs: list[ToolCallResult] = []
    prompt_tokens = 0
    completion_tokens = 0
    final_tps = 0.0
    run_success = False
    final_response = ""
    recent_calls: dict[tuple[str, str], int] = {}
    recovery_pending: dict[str, object] | None = None
    publication_reminders = 0
    publication_confirmed = False
    publication_chat_name = str(required_publication_chat_name or "").strip()

    def assess(draft):
        nonlocal review_count, missing_operation_reminded
        if not decisions:
            return ""
        if plan and plan.get("requires_tool") and not tool_outputs:
            if missing_operation_reminded:
                review_count = 2
            missing_operation_reminded = True
            return ("No tools were called. The task requires an actual operation. Use a native tool call "
                    "to obtain the result before answering, and preserve the exact requested output format.")
        review_count += 1
        if plan and plan.get("exact_words") and len(draft.split()) != plan["exact_words"]:
            return (f"Return exactly {plan['exact_words']} words in total. The draft had {len(draft.split())}. "
                    "Use the existing results. Omit labels, punctuation separators and commentary.")
        if not draft.strip():
            return "The proposed answer was empty. Provide the requested result."
        if stop_requested():
            return "The run was stopped."
        try:
            verdict = decisions.review(user_prompt, plan, draft, tool_outputs)
        except (ValueError, TypeError, RuntimeError) as exc:
            _log_file_only(f"[review] Invalid decision: {exc}")
            return "Completion could not be verified."
        if stop_requested():
            return "The run was stopped."
        issues = []
        if not verdict["complete"] or verdict["issues"]:
            detail = " ".join([*verdict["issues"], verdict["next_action"]]).strip()
            issues.append(detail[:700] or "Incomplete task.")
        if plan and plan.get("json_only"):
            try:
                json.loads(draft)
            except ValueError:
                issues.append("The requested JSON could not be parsed. Return valid JSON alone.")
        if plan and plan.get("source_links") and any(not out.is_error for out in tool_outputs):
            problem = citation_problem(tool_outputs, draft)
            if problem:
                issues.append(problem)
        return " ".join(issues)

    full_text = {}
    cache_token = run_full_text.set(full_text)

    def check_document(path, content):
        issue = decisions.check_document(user_prompt, path, content)
        return "Run stopped." if stop_requested() else issue

    review_token = document_review.set(check_document if decisions else None)
    try:
        for round_num in range(1, config.max_iterations + 1):
            current_tool_defs = tool_defs
            current_catalog_gates = catalog_gates
            current_active_tool_names = set(active_tool_names or set()) if active_tool_names is not None else None
            current_all_known_tool_names = set(current_active_tool_names or set())
            if tool_runtime_provider is not None:
                runtime = tool_runtime_provider() or {}
                current_tool_defs = runtime.get("tool_defs", current_tool_defs)
                current_catalog_gates = runtime.get("catalog_gates", current_catalog_gates)
                current_active_tool_names = set(runtime.get("active_tool_names", current_active_tool_names) or set())
                current_all_known_tool_names = set(runtime.get("all_known_tool_names", current_all_known_tool_names) or set())
                missing_selected = list(runtime.get("missing_selected", []) or [])
                if missing_selected:
                    missing_names = ", ".join(missing_selected)
                    correction = (
                        f"Previously selected tool(s) are no longer present in the current runtime inventory: {missing_names}. "
                        "They were removed from the active set. Inspect the tool catalog and choose another tool if you still need that capability."
                    )
                    messages.append({"role": "user", "content": correction})
                    context_map.append({"round": round_num, "role": "user", "label": "[missing tool correction]", "chars": len(correction), "auto_key": None, "msg_idx": len(messages) - 1})
            if scheduled_binding and (not publication_chat_name or publication_confirmed):
                attempts.blocked.add("delivery_publish_html")
            if attempts.blocked:
                current_tool_defs = [t for t in current_tool_defs or []
                                     if t["function"]["name"] not in attempts.blocked]
                if current_active_tool_names is not None:
                    current_active_tool_names -= attempts.blocked
            if stop_requested():
                clear_stop()
                _log(f"[/stoprun] Stop requested - halting before round {round_num}.")
                final_response = "[Run stopped by /stoprun. The previous response may be incomplete.]"
                break

            if (round_num == draft_round and tool_outputs and not review_count
                    and not publication_chat_name and not recovery_pending):
                current_tool_defs = []
                instruction = ("Draft your answer now using verified results. Include relevant limitations. "
                               "If a necessary action or check is outstanding, identify the specific gap.")
                messages.append(dict(role="user", content=instruction))
                context_map.append(dict(round=round_num, role="user", label="draft for review",
                                        chars=len(instruction), auto_key=None, msg_idx=len(messages) - 1))
            if round_num == config.max_iterations and tool_outputs:
                current_tool_defs = []
                synthesis_instruction = (
                    "This is the final response turn. Do not call any more tools. "
                    "Follow the exact output format or schema requested in the original user prompt. "
                    "For persistent-task checkpoints, return the required JSON fields; if work remains, "
                    "use status=continue with a specific next_action, and never claim completion unless "
                    "all criteria are verified. "
                    "Use the successful tool results already gathered to answer the user's request directly, "
                    "including relevant caveats from those results. Do not describe the tool process or dump raw tool output."
                )
                if any(output.function == "koredata_research" for output in tool_outputs):
                    synthesis_instruction += (
                        " Tie each factual claim directly to a retrieved passage and its URL. "
                        "Check names, places, dates and numbers against the cited text. Omit unsupported details. "
                        "Flag unresolved disagreements and missing evidence. A query match alone proves nothing."
                    )
                messages.append({"role": "user", "content": synthesis_instruction})
                context_map.append({
                    "round": round_num,
                    "role": "user",
                    "label": "[final synthesis instruction]",
                    "chars": len(synthesis_instruction),
                    "auto_key": None,
                    "msg_idx": len(messages) - 1,
                })
                _log_file_only(f"[progress] Round {round_num}: reserved for final synthesis without tools.")

            _log_section(f"TOOL ROUND {round_num}")
            if selection is not None:
                current_tool_defs = selection.for_round(current_tool_defs, tool_outputs, review_count, round_num)
            _log_file_only(f"[progress] Round {round_num}: calling model...")
            thread_chars, compact_count = assess_compact(context_map, messages, round_num, config.num_ctx, save_fn=working_data_auto_save)
            if compact_count:
                _log_file_only(f"[context] compacted {compact_count} message(s) (threshold {COMPACT_THRESHOLD:.0%} exceeded)")
            _log_file_only(f"[context] thread: {thread_chars:,} chars (~{thread_chars // 4:,} tok est.) | window: {config.num_ctx:,} | remaining est.: ~{config.num_ctx - thread_chars // 4:,}")

            # Compute this after tool selection. Keep history free of stale or repeated guidance.
            request_messages = messages
            guidance = koredata_research_guidance({
                tool["function"]["name"] for tool in current_tool_defs or [] if tool.get("function", {}).get("name")
            })
            if guidance and messages and messages[0]["role"] == "system":
                system = {**messages[0], "content": messages[0]["content"] + "\n\n" + guidance}
                request_messages = [system, *messages[1:]]

            try:
                request_num_ctx = choose_context_window(
                    config.num_ctx,
                    request_messages,
                    current_tool_defs if current_tool_defs else None,
                )
                _log_file_only(f"[context] request window: {request_num_ctx:,} / {config.num_ctx:,} tokens")
                result = call_llm_chat(
                    messages   = request_messages,
                    tools      = current_tool_defs if current_tool_defs else None,
                    num_ctx    = request_num_ctx,
                    on_token  = None if decisions else on_token,
                )
            except Exception as error:
                error_str = str(error)
                if "error parsing tool call" in error_str:
                    correction = (
                        "Your previous tool call could not be executed because the argument JSON was truncated or malformed. "
                        "Do not embed large multi-line strings directly in a tool call argument. Instead: (1) build the content using "
                        "code_execute and print() it, (2) save the output with working_data_save, then (3) pass the Working Data reference to the destination tool."
                    )
                    _log(f"[error] Tool call JSON parse error in round {round_num} - injecting correction message.")
                    messages.append({"role": "user", "content": correction})
                    context_map.append({"round": round_num, "role": "user", "label": "[tool-call correction injected]", "chars": len(correction), "auto_key": None, "msg_idx": len(messages) - 1})
                    continue
                _log(f"[error] LLM call failed in round {round_num}: {error}")
                final_response = f"(LLM call failed: {error})"
                break

            last_call_id = getattr(result, "call_id", None) or last_call_id
            prompt_tokens += result.prompt_tokens
            completion_tokens += result.completion_tokens
            final_tps = result.tokens_per_second
            _log(f"Round {round_num} TPS: {final_tps:.1f} tok/s  ({result.completion_tokens} completion | {result.prompt_tokens:,} prompt tokens)")
            _log_file_only(f"[context] actual prompt tokens used: {result.prompt_tokens:,} | remaining: ~{config.num_ctx - result.prompt_tokens:,}")
            thinking = (result.message.get("thinking") or result.message.get("reasoning") or "").strip()
            if thinking and getattr(result, "call_id", None) is None:
                _log_file_only(f"[thinking]\n{thinking}\n[/thinking]")

            tool_calls = list(result.tool_calls or [])

            if not tool_calls:
                candidate = format_candidate(result.response, plan)
                if publication_chat_name and not publication_confirmed:
                    if publication_reminders < 1:
                        publication_reminders += 1
                        correction = (
                            "Publication is still required for this scheduled email conversation. "
                            "Do not answer yet. Compose the finished report as valid HTML and call "
                            f"delivery_publish_html(chat_name={publication_chat_name!r}, html_body=...) now. "
                            "Automatic delivery is paused, but this explicit publication call sends the email."
                        )
                        _log_file_only("[delivery] Model attempted to finish before explicit HTML publication; retrying.")
                        messages.append({"role": "user", "content": correction})
                        context_map.append({"round": round_num, "role": "user", "label": "[delivery publication required]", "chars": len(correction), "auto_key": None, "msg_idx": len(messages) - 1})
                        continue
                    final_response = (
                        "I could not publish the scheduled email because delivery_publish_html did not confirm delivery."
                    )
                    run_success = False
                    _log(final_response)
                    break
                elif recovery_pending is not None:
                    reminders_sent = int(recovery_pending.get("reminders_sent") or 0)
                    if reminders_sent < 1:
                        reminder = _build_tool_recovery_reminder(recovery_pending)
                        recovery_pending["reminders_sent"] = reminders_sent + 1
                        recent_calls.clear()
                        _log_file_only(f"[warn] Round {round_num}: model attempted to finish while tool recovery was still pending - injecting reminder.")
                        messages.append({"role": "user", "content": reminder})
                        context_map.append({"round": round_num, "role": "user", "label": "[tool recovery reminder]", "chars": len(reminder), "auto_key": None, "msg_idx": len(messages) - 1})
                        continue
                    final_response = "I could not complete the task because the required tool recovery did not succeed."
                    _log(final_response)
                    break
                else:
                    problem = assess(candidate)
                    if problem:
                        if review_count < 2 and round_num < config.max_iterations and not stop_requested():
                            feedback = ("Completion review found gaps. Correct these within the original scope. "
                                        "Do not repeat completed side effects. " + problem)
                            for role, content in (("assistant", candidate), ("user", feedback)):
                                messages.append(dict(role=role, content=content))
                                context_map.append(dict(round=round_num, role=role, label="completion review",
                                                        chars=len(content), auto_key=None, msg_idx=len(messages) - 1))
                            continue
                        final_response = "I could not verify completion. " + problem
                        break
                    reviewed = True
                    final_response = candidate
                    if not final_response and tool_outputs and not decisions:
                        final_response = build_fallback_answer(user_prompt, tool_outputs)
                        _log_file_only(
                            "[warn] Final model response was empty; returning a fallback from completed tool results."
                        )
                    run_success = bool(final_response)
                    if not quiet or not candidate or getattr(result, "call_id", None) is None:
                        _log(final_response)
                    _log_file_only(f"[progress] Round {round_num}: model gave final answer.")
                    messages.append({"role": "assistant", "content": final_response})
                    context_map.append({"round": round_num, "role": "asst", "label": "final answer", "chars": len(final_response), "auto_key": None, "msg_idx": len(messages) - 1})
                    break

            _log(f"Round {round_num}: model requested {len(tool_calls)} tool call(s).")
            _log_file_only("[progress] Executing tool calls...")
            recent_calls = {key: n for key, n in recent_calls.items() if round_num - n <= 3}
            recovery_pending = None

            # Strip planning text when tool calls are present - the spec allows empty content
            # alongside tool_calls, and the planning prose adds tokens to every subsequent round
            # without providing information the model needs.
            assistant_content = "" if tool_calls else (result.response or "")
            messages.append({"role": "assistant", "content": assistant_content, "tool_calls": tool_calls})
            context_map.append({"round": round_num, "role": "asst", "label": f"(tool calls x{len(tool_calls)})", "chars": len(assistant_content), "auto_key": None, "msg_idx": len(messages) - 1})

            round_outputs: list[ToolCallResult] = []
            round_recovery_events: list[dict[str, object]] = []
            for tc_idx, tool_call in enumerate(tool_calls):
                tc_id = tool_call.get("id", "")
                tc_func = tool_call.get("function", {})
                func_name = tc_func.get("name", "")
                raw_args = tc_func.get("arguments", "{}")
                try:
                    arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    if not isinstance(arguments, dict):
                        raise ValueError("Tool arguments must be a JSON object")
                except (ValueError, TypeError) as exc:
                    _log(f"  [warn] Could not parse arguments for {func_name}: {exc} - raw: {raw_args!r}")
                    error_content = f"[SKILL_ERROR] Malformed tool call - could not parse JSON arguments for {func_name}: {exc}"
                    error_output = ToolCallResult(tool=func_name, function=func_name, module="", arguments={}, result=error_content, status="error", error=str(exc))
                    round_outputs.append(error_output)
                    tool_outputs.append(error_output)
                    messages.append({"role": "tool", "tool_call_id": tc_id, "name": func_name, "content": error_content})
                    context_map.append({"round": round_num, "role": "tool", "label": func_name, "chars": len(error_content), "auto_key": None, "msg_idx": len(messages) - 1})
                    continue
                try:
                    func_name, arguments, normalization_note = normalize_tool_request(func_name, arguments)
                    if selection is not None:
                        selection.check_offered(func_name)
                    check_array_limits(func_name, arguments, current_tool_defs)
                    if func_name == "delivery_publish_html" and scheduled_binding and (
                            not publication_chat_name or publication_confirmed
                            or arguments.get("chat_name") != scheduled_binding):
                        raise ToolRequestNormalizationError("No pending publication for this scheduled destination.")
                except ToolRequestNormalizationError as exc:
                    _log(f"  [warn] Invalid arguments for {func_name}: {exc}")
                    error_content = f"[SKILL_ERROR] Invalid tool call for {func_name}: {exc}"
                    error_output = ToolCallResult(tool=func_name, function=func_name, module="", arguments=arguments, result=error_content, status="error", error=str(exc))
                    round_outputs.append(error_output)
                    tool_outputs.append(error_output)
                    messages.append({"role": "tool", "tool_call_id": tc_id, "name": func_name, "content": error_content})
                    context_map.append({"round": round_num, "role": "tool", "label": func_name, "chars": len(error_content), "auto_key": None, "msg_idx": len(messages) - 1})
                    continue
                key = tool_call_fingerprint({"function": {"name": func_name, "arguments": arguments}})
                previous = attempts.completed.get(key) or recent_calls.get(key)
                rate_limit = attempts.rate_limit_notice(func_name, arguments)
                if rate_limit or previous or func_name in attempts.blocked:
                    correction = rate_limit or (f"[Duplicate request skipped] {func_name} already ran in round {previous}. "
                                  "Use that result, change the request or try another approach." if previous else
                                  f"{func_name} is unavailable for this run. Use another approach or report the gap.")
                    _log(f"  {correction}")
                    messages.append({"role": "tool", "tool_call_id": tc_id, "name": func_name, "content": correction})
                    context_map.append({"round": round_num, "role": "tool", "label": func_name, "chars": len(correction), "auto_key": None, "msg_idx": len(messages) - 1})
                    continue
                _log(f"  -> {func_name}({', '.join(f'{k}={v!r}' for k, v in arguments.items())})")
                if normalization_note:
                    _log_file_only(f"[tool-normalize] {normalization_note}")
                output                = None
                recovery_event        = None
                auto_collection_manifest = None
                try:
                    ref = str(arguments.get("refid") or "").strip() if func_name == "koredata_get_full_text" else ""
                    if ref and ref in full_text and (current_active_tool_names is None or func_name in current_active_tool_names):
                        output = ToolCallResult(tool=func_name, function=func_name, module="KoreData",
                                                arguments=arguments, result=full_text[ref])
                    else:
                        output = execute_tool_call(func_name, arguments, config.skills_payload, original_request,
                                                   current_catalog_gates, current_active_tool_names)
                        if ref and not output.is_error and isinstance(output.result, dict) and not output.result.get("error"):
                            full_text[ref] = output.result
                except Exception as exc:
                    recovery_event = _classify_tool_recovery(
                        func_name,
                        active_tool_names=current_active_tool_names,
                        all_known_tool_names=current_all_known_tool_names,
                    )
                    if recovery_event.get("classification") != "active_known":
                        round_recovery_events.append(recovery_event)
                    result_content = f"Error executing {func_name}: {exc}"
                    output = ToolCallResult(tool=func_name, function=func_name, module="", arguments=arguments, result=result_content, status="error", error=str(exc))

                attempts.record(func_name, key, output, round_num)
                # Unknown tools may change state, so don't suppress reads across them.
                if not output.is_error and not func_name.endswith(("_get", "_read", "_search", "_list", "_inspect", "_ls")):
                    recent_calls.clear()
                if (func_name != "get_datetime_data" and not func_name.endswith(("_status", "_poll"))
                        and not (output.is_error and output.failure_details()["retryable"])):
                    recent_calls[key] = round_num
                raw_result_content = output["result"]
                if (
                    func_name == "delivery_publish_html"
                    and str(arguments.get("chat_name") or "").strip() == publication_chat_name
                    and not output.get("is_error")
                    and isinstance(raw_result_content, dict)
                    and (
                        raw_result_content.get("published") is True
                        or "already published" in str(raw_result_content.get("reason") or "").lower()
                    )
                ):
                    publication_confirmed = True
                    _log_file_only(f"[delivery] Explicit HTML publication confirmed for {publication_chat_name}.")
                if not output.get("is_error"):
                    try:
                        auto_collection_manifest = auto_route_working_data_result(func_name, arguments, raw_result_content)
                    except Exception as exc:
                        _log_file_only(f"[working-data-auto-route] skipped for {func_name}: {exc}")
                if auto_collection_manifest:
                    save_routed_collection()
                result_content = auto_collection_manifest or raw_result_content
                if not isinstance(result_content, str):
                    result_content = json.dumps(result_content, default=str)
                if output.get("is_error"):
                    result_content = f"[SKILL_ERROR] {result_content}\n{json.dumps(output.failure_details())}"

                is_working_data_reader = func_name.lower().startswith("working_data_")
                auto_working_data_key = None
                preserve_exact_python_output = func_name.lower() == "python_execute"
                if not output.get("is_error") and not is_working_data_reader and isinstance(result_content, str) and (len(result_content) >= TOOL_MSG_AUTO_WORKING_DATA_MIN or preserve_exact_python_output) and not auto_collection_manifest:
                    auto_working_data_key = _derive_auto_working_data_key(func_name, arguments, round_num, tc_idx + 1)
                    recent_calls = {k: n for k, n in recent_calls.items() if not k[0].startswith("working_data_")}
                    working_data_auto_save(auto_working_data_key, result_content)
                    working_data_pin(auto_working_data_key)

                # Build thread content: add provenance envelope for data tools, then truncate.
                # The Working Data copy keeps the raw content available outside the prompt.
                thread_content = _build_data_envelope(func_name, arguments, result_content) if not output.get("is_error") else result_content
                if func_name in attempts.blocked:
                    thread_content += "\nThis method failed repeatedly or is unavailable. Change approach or report the gap."
                if notice := attempts.rate_limit_notice(func_name, arguments):
                    thread_content += "\n" + notice
                if (
                    not output.get("is_error")
                    and func_name in {"koredocs_doc_create", "koredocs_doc_create_from_working_data", "koredocs_file_create"}
                    and isinstance(raw_result_content, dict)
                ):
                    file_id = raw_result_content.get("id")
                    artifact_id = raw_result_content.get("artifact_id")
                    if file_id is not None and artifact_id:
                        thread_content += (
                            "\n[PERSISTED_ARTIFACT_VERIFICATION_REQUIRED] Capture this authoritative "
                            f"File ID {file_id} and Artifact ID {artifact_id}. Before reporting success, "
                            f"call koredocs_file_get(id={file_id}) or koredocs_files_metadata_search and "
                            "verify the persisted content and metadata. Do not rely on an earlier attempt or conversation memory."
                        )
                if output.get("is_error"):
                    lowered_error = result_content.lower()
                    if "path escapes data directory" in lowered_error or "not allowed" in lowered_error:
                        thread_content += "\n[TERMINAL_POLICY_DENIAL] Do not retry this path or search for a workaround. Explain the boundary and offer an allowed path only if useful."
                    elif "blocked in the sandbox" in lowered_error or "open() is blocked" in lowered_error:
                        thread_content += "\n[TERMINAL_SANDBOX_DENIAL] Do not retry the blocked import or file operation. Use a dedicated tool or a safe computation-only alternative."
                if auto_working_data_key:
                    thread_content += (
                        f"\n[exact tool-result Working Data key: {auto_working_data_key}; "
                        f"use {{working_data:{auto_working_data_key}}} or working_data_get to preserve this exact value]"
                    )
                if auto_working_data_key and len(thread_content) > TOOL_MSG_MAX_CHARS:
                    thread_content = thread_content[:TOOL_MSG_MAX_CHARS] + f"\n... [truncated - full content auto-saved to Working Data key: {auto_working_data_key}]"

                _log(f"     {trunc(str(result_content), 120)}")
                round_outputs.append(output)
                tool_outputs.append(output)
                if not output.get("is_error"):
                    try:
                        from sessions.tool_selection import note_tool_used
                        note_tool_used(func_name)
                    except Exception as exc:
                        _log_file_only(f"[tool-selection] could not promote MRU tool '{func_name}': {exc}")
                messages.append({"role": "tool", "tool_call_id": tc_id, "name": func_name, "content": thread_content})
                context_map.append({"round": round_num, "role": "tool", "label": func_name, "chars": len(thread_content), "auto_key": auto_working_data_key, "msg_idx": len(messages) - 1})

            if round_recovery_events:
                recovery_pending = dict(round_recovery_events[0])
                recovery_pending["reminders_sent"] = 0
                correction = _build_tool_recovery_message(recovery_pending)
                _log_file_only(
                    f"[tool-recovery] {recovery_pending.get('classification')}: requested={recovery_pending.get('requested_tool')} corrected={recovery_pending.get('corrected_tool', '')}"
                )
                messages.append({"role": "user", "content": correction})
                context_map.append({"round": round_num, "role": "user", "label": "[tool recovery correction]", "chars": len(correction), "auto_key": None, "msg_idx": len(messages) - 1})

            if on_tool_round_complete is not None:
                try:
                    on_tool_round_complete(round_outputs)
                except TypeError:
                    try:
                        on_tool_round_complete()
                    except Exception as exc:
                        _log_file_only(f"[error] on_tool_round_complete callback failed: {exc}")
                except Exception as exc:
                    _log_file_only(f"[error] on_tool_round_complete callback failed: {exc}")

            _log_file_only(f"TOOL ROUND {round_num} - EXECUTION FLOW")
            try:
                _log_file_only(format_tool_outputs(round_outputs))
            except Exception as exc:
                _log_file_only(f"[error] Could not format tool-round diagnostics: {exc}")
        else:
            _log("[warn] Max tool rounds exhausted - requesting final synthesis.")
            try:
                synthesis_messages = messages + [{"role": "user", "content": "Based on the tool results above, please answer my original question now."}]
                result = call_llm_chat(
                    messages   = synthesis_messages,
                    tools      = None,
                    num_ctx    = choose_context_window(config.num_ctx, synthesis_messages),
                )
                final_response = format_candidate(result.response, plan)
                last_call_id = getattr(result, "call_id", None) or last_call_id
                prompt_tokens += result.prompt_tokens
                completion_tokens += result.completion_tokens
                final_tps = result.tokens_per_second
                if getattr(result, "call_id", None) is None:
                    _log_section("FINAL RESPONSE")
                    thinking = (result.message.get("thinking") or result.message.get("reasoning") or "").strip()
                    if thinking:
                        _log_file_only(f"[thinking]\n{thinking}\n[/thinking]")
                    _log(final_response)
                elif not quiet:
                    _log(final_response)
                if not final_response and tool_outputs and not decisions:
                    _log_file_only("[warn] Synthesis returned empty - falling back to tool-output summary.")
                    final_response = build_fallback_answer(user_prompt, tool_outputs)
                    _log(final_response)
                run_success = bool(final_response)
            except Exception as error:
                final_response = f"(synthesis failed: {error})"
    except Exception as error:
        _log_file_only(f"[error] Unhandled tool-loop error: {type(error).__name__}: {error}")
        final_response = (
            build_fallback_answer(user_prompt, tool_outputs)
            if tool_outputs and not decisions
            else "(Agent workflow failed before it could produce a response. Please retry.)"
        )
        run_success = False
    finally:
        document_review.reset(review_token)
        run_full_text.reset(cache_token)
        working_data_unpin_all()
    if run_success and not reviewed:
        problem = assess(final_response)
        if problem:
            final_response = "I could not verify completion. " + problem
            run_success = False
    if decisions:
        prompt_tokens     += decisions.prompt_tokens
        completion_tokens += decisions.completion_tokens
        last_call_id       = decisions.call_id or last_call_id
    if recovery_pending is not None and run_success:
        run_success = False
        final_response = "I could not complete the task because the required tool recovery did not succeed."
    if publication_chat_name and not publication_confirmed:
        run_success = False
        final_response = "I could not publish the scheduled email because delivery_publish_html did not confirm delivery."
    if decisions and on_token and run_success:
        on_token(final_response)
    try:
        report_research(last_call_id, tool_outputs, run_success, prompt_tokens + completion_tokens, time.monotonic() - started)
    except Exception as exc:
        _log_file_only(f"[research] Metrics unavailable: {exc}")
    return final_response, prompt_tokens, completion_tokens, run_success, final_tps, tool_outputs
