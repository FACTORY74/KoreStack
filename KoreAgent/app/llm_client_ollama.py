# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Ollama-specific client: model management, process lifecycle, runtime status, and the
# /api/generate legacy endpoint, and native /api/chat.
#
# All functions that require Ollama-specific APIs (/api/tags, /api/generate, /api/ps, ollama serve)
# live here. Shared host, logging, and request utilities are accessed through
# llm_client_core as _core.
# MARK: FUNCTIONS
# Primary types: OllamaCallResult.
# Function inventory:
# - configure_ollama_sampling_options: Configures ollama sampling options for this module.
# - get_ollama_sampling_config: Returns ollama sampling config for this module.
# - get_ollama_offload_mode: Returns ollama offload mode for this module.
# - set_ollama_offload_mode: Sets ollama offload mode for this module.
# - get_ollama_request_options: Returns ollama request options for this module.
# - _per_request_context_enabled: Implements the  per request context enabled operation for this module.
# - is_ollama_running: Checks whether ollama running is true.
# - ensure_ollama_running: Ensures ollama running for this module.
# - recover_ollama_runtime: Recovers ollama runtime for this module.
# - list_ollama_models: Lists ollama models for this module.
# - preload_ollama_model: Loads ollama model for this module.
# - get_ollama_ps_rows: Returns ollama ps rows for this module.
# - _get_ollama_ps_rows_remote: Implements the  get ollama ps rows remote operation for this module.
# - get_running_model_row: Returns running model row for this module.
# - format_running_model_report: Formats running model report for this module.
# - stop_model: Stops model for this module.
# - _native_chat_messages: Implements the  native chat messages operation for this module.
# - _openai_tool_calls: Implements the  openai tool calls operation for this module.
# - call_ollama_chat: Implements the call ollama chat operation for this module.
# - call_ollama_extended: Implements the call ollama extended operation for this module.
# - call_ollama: Implements the call ollama operation for this module.
# ====================================================================================================


# ====================================================================================================
# MARK: IMPORTS
# ====================================================================================================
import json
import math
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

import llm_client_core as _core
import llm_hub
from utils.workspace_utils import trunc


# ====================================================================================================
# MARK: HEALTH CHECK
# ====================================================================================================
_ollama_recovery_lock: threading.Lock = threading.Lock()

DEFAULT_OLLAMAHOST = _core.DEFAULT_OLLAMAHOST
OLLAMA_CLOUD_HOST  = "https://api.ollama.com"

_ollama_temperature:         float = 0.8
_ollama_temperature_enabled: bool  = False
_ollama_seed:                int   = 0
_ollama_seed_enabled:        bool  = False
_ollama_offload_mode:        str   = "autogpu"
_OLLAMA_OFFLOAD_MODES: frozenset[str] = frozenset({"forcecpu", "forcegpu", "autogpu"})
_ollama_settings_lock: threading.RLock = threading.RLock()

_RUNNER_RECOVERY_ATTEMPTS: int = 2
_KEEP_ALIVE_FOREVER:      int = -1
_RUNNER_CRASH_MARKERS: tuple[str, ...] = (
    "llama-server process has terminated",
    "rocm error",
    "unspecified launch failure",
    "stack-based buffer",
)


@dataclass
class OllamaCallResult:
    """Structured return from call_ollama_extended, including token usage and throughput."""
    response:                str
    prompt_tokens:           int
    completion_tokens:       int
    total_tokens:            int
    eval_duration_ns:        int = 0
    prompt_eval_duration_ns: int = 0

    @property
    def tokens_per_second(self) -> float:
        """Return completion throughput in tokens per second."""
        if self.eval_duration_ns <= 0 or self.completion_tokens <= 0:
            return 0.0
        return self.completion_tokens / (self.eval_duration_ns / 1_000_000_000)


def _coerce_config_bool(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def configure_ollama_sampling_options(
    temperature: object = 0.8,
    temperature_enabled: object = False,
    seed: object = 0,
    seed_enabled: object = False,
) -> None:
    """Set config-file-controlled Ollama sampling options for future requests."""
    global _ollama_temperature, _ollama_temperature_enabled, _ollama_seed, _ollama_seed_enabled
    try:
        normalized_temperature = float(temperature)
    except (TypeError, ValueError):
        normalized_temperature = 0.8
    if not math.isfinite(normalized_temperature):
        normalized_temperature = 0.8
    try:
        normalized_seed = int(seed)
    except (TypeError, ValueError):
        normalized_seed = 0

    with _ollama_settings_lock:
        _ollama_temperature         = normalized_temperature
        _ollama_temperature_enabled = _coerce_config_bool(temperature_enabled)
        _ollama_seed                = normalized_seed
        _ollama_seed_enabled        = _coerce_config_bool(seed_enabled)


def get_ollama_sampling_config() -> dict:
    """Return the active Ollama sampling values."""
    with _ollama_settings_lock:
        return {
            "temperature":         _ollama_temperature,
            "temperature_enabled": _ollama_temperature_enabled,
            "seed":                _ollama_seed,
            "seed_enabled":        _ollama_seed_enabled,
        }


def get_ollama_offload_mode() -> str:
    """Return the requested Ollama CPU/GPU offload policy."""
    with _ollama_settings_lock:
        return _ollama_offload_mode


def set_ollama_offload_mode(mode: str) -> None:
    """Set the requested Ollama CPU/GPU offload policy."""
    normalized = mode.strip().lower()
    if normalized not in _OLLAMA_OFFLOAD_MODES:
        raise ValueError(f"Unknown Ollama offload mode: {mode}")
    global _ollama_offload_mode
    with _ollama_settings_lock:
        _ollama_offload_mode = normalized


def get_ollama_request_options(num_ctx: int | None = None) -> dict:
    """Build native Ollama request options for sampling and offload."""
    options = {} if llm_hub.enabled() else {"num_predict": _core.get_active_max_predict()}
    if num_ctx is not None:
        options["num_ctx"] = num_ctx
    with _ollama_settings_lock:
        temperature_enabled = _ollama_temperature_enabled
        temperature         = _ollama_temperature
        seed_enabled        = _ollama_seed_enabled
        seed                = _ollama_seed
        offload_mode        = _ollama_offload_mode
    if temperature_enabled:
        options["temperature"] = temperature
    if seed_enabled:
        options["seed"] = seed
    if offload_mode == "forcecpu":
        options["num_gpu"] = 0
    elif offload_mode == "forcegpu":
        options["num_gpu"] = 999
    return options


def _cpu_fallback_enabled() -> bool:
    """Return whether repeated local GPU runner crashes may fall back to CPU."""
    configured = str(os.environ.get("KORE_OLLAMA_CPU_FALLBACK", "")).strip().lower()
    return configured not in {"0", "false", "no", "off"}


def _per_request_context_enabled() -> bool:
    """Return whether native requests may replace Ollama's loaded runner context.

    Linux runners must receive the requested context: without it, the server's
    model default silently overrides KoreAgent's context policy.  Windows keeps
    the conservative opt-in default because the Windows/ROCm runner has crashed
    while warming a replacement context.  The environment variable always wins
    on either platform.
    """
    configured = str(os.environ.get("KORE_OLLAMA_PER_REQUEST_CONTEXT", "")).strip().lower()
    if configured:
        return configured in {"1", "true", "yes", "on"}
    return os.name != "nt"


def is_ollama_running(host: str | None = None) -> bool:
    host = host or _core.get_active_host()
    try:
        if llm_hub.enabled():
            llm_hub.request("config", timeout=3)
            return True
        _core._request_json(url=f"{host.rstrip('/')}/api/tags", timeout=3.0)
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------------------------------------
def ensure_ollama_running(
    host: str | None = None,
    start_if_needed: bool = True,
    wait_seconds: float = 20.0,
    verbose: bool = False,
) -> None:
    """Passively require an already-running Ollama server.

    KoreStack owns the local Ollama lifecycle.  This client never starts or
    restarts a daemon, regardless of the legacy ``start_if_needed`` value.
    """
    host = host or _core.get_active_host()

    if llm_hub.enabled():
        llm_hub.request("config")
        return

    # Skip the health-check HTTP round-trip if this host was confirmed healthy recently.
    if _core.is_host_health_cached(host):
        return

    if is_ollama_running(host=host):
        _core.mark_host_healthy(host)
        return

    del start_if_needed, wait_seconds
    if verbose:
        print(f"Ollama is not reachable at {host}. Start it from the KoreStack landing page.", flush=True)
    raise RuntimeError(f"Ollama is not reachable at {host}. Start it from the KoreStack landing page.")


def _is_runner_crash(detail: str) -> bool:
    normalized = detail.lower()
    return any(marker in normalized for marker in _RUNNER_CRASH_MARKERS)


def recover_ollama_runtime(host: str, *, attempt: int, detail: str) -> bool:
    """Recover a failed local Ollama runtime before retrying one interrupted request.

    A runner crash can leave the Ollama HTTP daemon alive, in which case the next
    request reloads the model. If the daemon has exited, KoreStack must start it
    from the landing page; this client deliberately does not launch processes.
    """
    _core.invalidate_host_health(host)
    delay_seconds = min(4.0, float(attempt + 1))
    _core.log_to_session(
        f"[Ollama recovery] Attempt {attempt + 1}/{_RUNNER_RECOVERY_ATTEMPTS}: "
        f"{trunc(detail, 180)}"
    )
    if (
        attempt > 0
        and _is_runner_crash(detail)
        and _core._is_local_host(host)
        and _cpu_fallback_enabled()
        and get_ollama_offload_mode() == "autogpu"
    ):
        set_ollama_offload_mode("forcecpu")
        _core.log_to_session(
            "[Ollama recovery] Repeated GPU runner crash; retrying with CPU offload. "
            "Set KORE_OLLAMA_CPU_FALLBACK=0 to disable this fallback."
        )
    time.sleep(delay_seconds)

    with _ollama_recovery_lock:
        if is_ollama_running(host):
            _core.mark_host_healthy(host)
            _core.log_to_session("[Ollama recovery] Daemon is healthy; retrying so Ollama reloads the runner.")
            return True
        _core.log_to_session("[Ollama recovery] Daemon is unavailable. Start Ollama from the KoreStack landing page.")
        return False


def _retry_after_runtime_failure(
    *,
    host: str,
    detail: str,
    recovery_attempt: int,
) -> bool:
    """Recover a known transient runtime failure and report whether to retry."""
    if recovery_attempt >= _RUNNER_RECOVERY_ATTEMPTS:
        return False
    if not _is_runner_crash(detail) and is_ollama_running(host):
        return False
    return recover_ollama_runtime(host, attempt=recovery_attempt, detail=detail)


# ====================================================================================================
# MARK: MODEL LISTING
# ====================================================================================================
def list_ollama_models(host: str | None = None, *, start_if_needed: bool = False) -> list[str]:
    """List installed model IDs without starting a local Ollama daemon by default."""
    if llm_hub.enabled():
        return llm_hub.models()
    host = host or _core.get_active_host()
    del start_if_needed
    if not is_ollama_running(host=host):
        return []
    body   = _core._request_json(url=f"{host.rstrip('/')}/api/tags", timeout=10.0)
    models = body.get("models", [])
    return [entry.get("model", "") for entry in models if entry.get("model")]


# ----------------------------------------------------------------------------------------------------
def preload_ollama_model(
    model_name: str,
    host: str | None = None,
    num_ctx: int | None = None,
    timeout: int | None = None,
) -> None:
    """Load an Ollama model without generating text and keep it resident.

    Ollama accepts a model-only generate request as a preload. Keeping the
    request non-streaming makes startup wait until the runner is ready.
    """
    model_name = model_name.strip()
    if not model_name:
        return
    if llm_hub.enabled():
        llm_hub.control("preload", model_name, get_ollama_request_options(num_ctx), timeout)
        return

    host = host or _core.get_active_host()
    ensure_ollama_running(host=host, start_if_needed=False)
    _core.log_to_session(f"[Ollama preload] {model_name}")

    payload: dict = {
        "model":      model_name,
        "stream":     False,
        "keep_alive": _KEEP_ALIVE_FOREVER,
    }
    requested_num_ctx = num_ctx if _per_request_context_enabled() else None
    options = get_ollama_request_options(requested_num_ctx)
    if options:
        payload["options"] = options

    effective_timeout = timeout if timeout is not None else _core.get_llm_timeout()
    try:
        _core._request_json(
            url     = f"{host.rstrip('/')}/api/generate",
            method  = "POST",
            payload = payload,
            timeout = effective_timeout,
        )
    except urllib.error.HTTPError as error:
        error_body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Ollama preload HTTP error {error.code}: {error_body}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"Unable to reach Ollama at {host}: {error.reason}") from error
    except TimeoutError as error:
        raise RuntimeError(f"Ollama preload timed out after {effective_timeout}s") from error
    except json.JSONDecodeError as error:
        raise RuntimeError("Ollama preload returned a non-JSON response") from error


# ====================================================================================================
# MARK: RUNTIME STATUS
# ====================================================================================================
def get_ollama_ps_rows() -> list[dict[str, str]]:
    """Return currently running models as a list of dicts with at least a 'name' key.

    For both local and remote Ollama hosts, prefer the HTTP /api/ps endpoint so
    passive UI status polling does not shell out to the local CLI.
    """
    if llm_hub.enabled():
        return [{"name": name} for name in llm_hub.models("resident")]
    return _get_ollama_ps_rows_remote(_core.get_active_host())


def _get_ollama_ps_rows_remote(host: str) -> list[dict[str, str]]:
    """Call /api/ps on a remote Ollama host and normalise the response into the same row shape."""
    try:
        data   = _core._request_json(f"{host.rstrip('/')}/api/ps", timeout=10.0)
        models = data.get("models") or []
    except Exception:
        return []

    rows = []
    for m in models:
        details    = m.get("details") or {}
        size_bytes = m.get("size", 0)
        size_gb    = f"{size_bytes / 1_073_741_824:.1f} GB" if size_bytes else ""
        size_vram  = m.get("size_vram", 0)
        vram_gb    = f"{size_vram / 1_073_741_824:.1f} GB" if size_vram else "0 B"
        rows.append({
            "name":       m.get("name", ""),
            "id":         m.get("digest", "")[:12],
            "size":       size_gb,
            "processor":  "100% GPU" if size_vram else "100% CPU",
            "vram":       vram_gb,
            "until":      m.get("expires_at", ""),
            "param_size": details.get("parameter_size", ""),
        })

    return rows


# ----------------------------------------------------------------------------------------------------
def get_running_model_row(model_name: str) -> dict[str, str] | None:
    rows             = get_ollama_ps_rows()
    running_names    = [row.get("name", "") for row in rows if row.get("name")]
    resolved_running = _core.resolve_model_name(model_name, running_names)

    if not resolved_running:
        return None

    for row in rows:
        if row.get("name", "").lower() == resolved_running.lower():
            return row

    return None


# ----------------------------------------------------------------------------------------------------
def format_running_model_report(model_name: str) -> str:
    row = get_running_model_row(model_name)
    if llm_hub.enabled():
        return f"KoreLLM: {model_name} {'resident' if row else 'not resident'}"
    if row is None:
        return f"Model runtime status: {model_name} not currently loaded (ollama ps)."

    size      = row.get("size", "unknown")
    processor = row.get("processor", "unknown")
    context   = row.get("context", row.get("param_size", "unknown"))
    until     = row.get("until", "unknown")
    running   = row.get("name", model_name)

    return (
        f"Model runtime status: {running} | size={size} | processor={processor} "
        f"| context={context} | until={until}"
    )


# ====================================================================================================
# MARK: MODEL UNLOAD
# ====================================================================================================
def stop_model(
    model_name: str,
    host: str | None = None,
) -> None:
    """Unload a model from VRAM immediately by sending keep_alive=0 to the generate endpoint.

    Ollama interprets a generate request with keep_alive=0 as an instruction to evict the
    model from memory as soon as the (empty) call completes.  Raises RuntimeError on failure.
    """
    if llm_hub.enabled():
        llm_hub.control("unload", model_name)
        return
    host    = host or _core.get_active_host()
    payload = {
        "model":      model_name,
        "prompt":     "",
        "keep_alive": 0,
        "stream":     False,
    }
    try:
        _core._request_json(
            url=f"{host.rstrip('/')}/api/generate",
            method="POST",
            payload=payload,
            timeout=30.0,
        )
    except urllib.error.HTTPError as error:
        error_body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Ollama HTTP error {error.code} stopping model: {error_body}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"Unable to reach Ollama at {host}: {error.reason}") from error


def stop_unmanaged_models(allowed_models: set[str] | list[str] | tuple[str, ...]) -> list[str]:
    """Unload resident models not included in the configured chat/System One pair."""
    if llm_hub.enabled():
        return []  # Shared models may be in use by other suite clients.
    allowed = {str(model).strip().casefold() for model in allowed_models if str(model).strip()}
    if not allowed:
        raise ValueError("At least one allowed Ollama model is required")

    stopped: list[str] = []
    failures: list[str] = []
    for row in get_ollama_ps_rows():
        model_name = str(row.get("name") or "").strip()
        if not model_name or model_name.casefold() in allowed:
            continue
        try:
            stop_model(model_name)
            stopped.append(model_name)
        except RuntimeError as error:
            failures.append(f"{model_name}: {error}")

    if failures:
        raise RuntimeError(f"Unable to unload unmanaged Ollama model(s): {'; '.join(failures)}")
    return stopped


# ====================================================================================================
# MARK: NATIVE CHAT
# ====================================================================================================
def _native_chat_messages(messages: list[dict]) -> list[dict]:
    """Convert the framework's OpenAI-shaped tool history to Ollama's native form."""
    native_messages: list[dict] = []
    for message in messages:
        converted = {key: value for key, value in message.items() if key not in {"tool_call_id", "name"}}
        if converted.get("role") == "tool":
            converted["tool_name"] = str(message.get("name") or "")

        tool_calls = converted.get("tool_calls")
        if isinstance(tool_calls, list):
            converted_calls: list[dict] = []
            for index, tool_call in enumerate(tool_calls):
                function = tool_call.get("function") if isinstance(tool_call, dict) else {}
                function = function if isinstance(function, dict) else {}
                arguments = function.get("arguments", {})
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except json.JSONDecodeError:
                        arguments = {}
                converted_calls.append({
                    "type": "function",
                    "function": {
                        "index":       index,
                        "name":        str(function.get("name") or ""),
                        "arguments":   arguments if isinstance(arguments, dict) else {},
                    },
                })
            converted["tool_calls"] = converted_calls
        native_messages.append(converted)
    return native_messages


def _openai_tool_calls(native_calls: object) -> list[dict]:
    """Convert Ollama native tool calls to the framework's existing loop contract."""
    converted: list[dict] = []
    for index, tool_call in enumerate(native_calls if isinstance(native_calls, list) else []):
        function = tool_call.get("function") if isinstance(tool_call, dict) else {}
        function = function if isinstance(function, dict) else {}
        arguments = function.get("arguments", {})
        converted.append({
            "id":   f"ollama-{index}",
            "type": "function",
            "function": {
                "name":      str(function.get("name") or ""),
                "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False),
            },
        })
    return converted


def call_ollama_chat(
    model_name: str,
    messages: list[dict],
    tools: list[dict] | None = None,
    host: str | None = None,
    num_ctx: int | None = None,
    timeout: int | None = None,
    on_token = None,
    _recovery_attempt: int = 0,
) -> _core.ChatCallResult:
    """Call Ollama's native chat API, preserving per-request runtime options."""
    host = host or _core.get_active_host()
    ensure_ollama_running(host=host, start_if_needed=False)

    last_user = next((trunc(message.get("content", ""), 32) for message in reversed(messages) if message.get("role") == "user"), "")
    ctx_str   = f"{num_ctx:,}" if num_ctx is not None and _per_request_context_enabled() else "server default"
    tool_str  = f" | {len(tools)} tools" if tools else ""
    _core.log_to_session(f"[Ollama native chat] {model_name} | ctx={ctx_str}{tool_str} | {last_user!r}")

    payload: dict = {
        "model":      model_name,
        "messages":   _native_chat_messages(messages),
        "stream":     on_token is not None,
        # Avoid idle eviction; explicit unloading or memory pressure can still evict it.
        "keep_alive": _KEEP_ALIVE_FOREVER,
        # Nemotron exposes a separate reasoning channel.  Leaving its native
        # default enabled makes ordinary chat and tool selection spend hundreds
        # of invisible tokens before it emits either content or a tool call.
        # KoreAgent does not consume that reasoning as an execution input, so
        # request the same direct-answer mode used for responsive chat.
        "think":    False,
    }
    if tools:
        payload["tools"] = tools
    requested_num_ctx = num_ctx if _per_request_context_enabled() else None
    options = get_ollama_request_options(requested_num_ctx)
    if options:
        payload["options"] = options

    effective_timeout = timeout if timeout is not None else _core.get_llm_timeout()
    started           = time.monotonic()
    try:
        if on_token is None:
            body = _core._request_json(
                url     = f"{host.rstrip('/')}/api/chat",
                method  = "POST",
                payload = payload,
                timeout = effective_timeout,
            )
        else:
            request = urllib.request.Request(
                url     = f"{host.rstrip('/')}/api/chat",
                data    = json.dumps(payload).encode("utf-8"),
                headers = {"Content-Type": "application/json"},
                method  = "POST",
            )
            text_parts: list[str] = []
            thinking_parts: list[str] = []
            tool_calls: list[dict] = []
            body: dict = {}
            with urllib.request.urlopen(request, timeout=effective_timeout) as response:
                for raw_line in response:
                    line = raw_line.decode("utf-8").strip()
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if not isinstance(chunk, dict):
                        raise RuntimeError("Ollama native chat returned an invalid stream chunk")
                    if chunk.get("error"):
                        raise RuntimeError(f"Ollama native chat stream error: {chunk['error']}")
                    message = chunk.get("message") if isinstance(chunk.get("message"), dict) else {}
                    content = str(message.get("content") or "")
                    thinking = str(message.get("thinking") or "")
                    if content:
                        text_parts.append(content)
                        on_token(content)
                    if thinking:
                        thinking_parts.append(thinking)
                    chunk_calls = message.get("tool_calls")
                    if isinstance(chunk_calls, list):
                        tool_calls.extend(chunk_calls)
                    body = chunk
                    if chunk.get("done") is True:
                        break
            if body.get("done") is not True:
                raise RuntimeError("Ollama native chat stream ended before completion")
            final_message = body.get("message") if isinstance(body.get("message"), dict) else {}
            body["message"] = {
                **final_message,
                "role":       str(final_message.get("role") or "assistant"),
                "content":    "".join(text_parts),
                "thinking":   "".join(thinking_parts),
                "tool_calls": tool_calls,
            }
    except urllib.error.HTTPError as error:
        error_body = error.read().decode("utf-8", errors="replace")
        error.close()
        detail = f"Ollama native chat HTTP error {error.code}: {error_body}"
        if _retry_after_runtime_failure(
            host=host,
            detail=detail,
            recovery_attempt=_recovery_attempt,
        ):
            return call_ollama_chat(
                model_name=model_name,
                messages=messages,
                tools=tools,
                host=host,
                num_ctx=num_ctx,
                timeout=timeout,
                on_token=on_token,
                _recovery_attempt=_recovery_attempt + 1,
            )
        raise RuntimeError(detail) from error
    except urllib.error.URLError as error:
        detail = f"Unable to reach Ollama at {host}: {error.reason}"
        if _retry_after_runtime_failure(
            host=host,
            detail=detail,
            recovery_attempt=_recovery_attempt,
        ):
            return call_ollama_chat(
                model_name=model_name,
                messages=messages,
                tools=tools,
                host=host,
                num_ctx=num_ctx,
                timeout=timeout,
                on_token=on_token,
                _recovery_attempt=_recovery_attempt + 1,
            )
        raise RuntimeError(detail) from error
    except TimeoutError as error:
        raise RuntimeError(f"Ollama native chat timed out after {effective_timeout}s") from error
    except json.JSONDecodeError as error:
        raise RuntimeError("Ollama native chat returned a non-JSON response") from error

    message = body.get("message") if isinstance(body.get("message"), dict) else {}
    if not message:
        raise RuntimeError(f"Ollama native chat response missing message: {body}")
    message = dict(message)
    message["tool_calls"] = _openai_tool_calls(message.get("tool_calls"))
    completion_tokens = int(body.get("eval_count") or 0)
    eval_duration_ns  = int(body.get("eval_duration") or 0)
    elapsed           = time.monotonic() - started
    tokens_per_second = (
        completion_tokens / (eval_duration_ns / 1_000_000_000)
        if completion_tokens > 0 and eval_duration_ns > 0
        else completion_tokens / elapsed if completion_tokens > 0 and elapsed > 0 else 0.0
    )
    return _core.ChatCallResult(
        message           = message,
        finish_reason     = str(body.get("done_reason") or ("tool_calls" if message["tool_calls"] else "stop")),
        prompt_tokens     = int(body.get("prompt_eval_count") or 0),
        completion_tokens = completion_tokens,
        tokens_per_second = tokens_per_second,
    )


# ====================================================================================================
# MARK: GENERATE
# ====================================================================================================
def call_ollama_extended(
    model_name: str,
    prompt: str,
    host: str | None = None,
    num_ctx: int | None = None,
    timeout: int | None = None,
) -> OllamaCallResult:
    """Call the Ollama generate endpoint and return the response with token usage counts.

    timeout defaults to the module-level _DEFAULT_LLM_TIMEOUT (set via set_llm_timeout()).
    """
    if llm_hub.enabled():
        body = llm_hub.infer("generate", prompt=prompt, options=get_ollama_request_options(num_ctx),
                             timeout=timeout)
        prompt_tokens = int(body.get("prompt_tokens") or 0)
        completion_tokens = int(body.get("completion_tokens") or 0)
        return OllamaCallResult(
            response=body["response"], prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens, total_tokens=prompt_tokens + completion_tokens,
            eval_duration_ns=int(body.get("eval_duration_ns") or 0),
            prompt_eval_duration_ns=int(body.get("prompt_eval_duration_ns") or 0),
        )
    host = host or _core.get_active_host()
    ensure_ollama_running(host=host, start_if_needed=False)

    preview = trunc(prompt.replace("\n", " "), 32)
    ctx_str = f"{num_ctx:,}" if num_ctx is not None else "default"
    _core.log_to_session(f"[LLM call] {model_name} | ctx={ctx_str} | {preview!r}")

    options = get_ollama_request_options(num_ctx)

    payload = {
        "model":      model_name,
        "prompt":     prompt,
        "stream":     False,
        # Match chat: request residency until stopped or memory pressure requires eviction.
        "keep_alive": _KEEP_ALIVE_FOREVER,
    }
    if options:
        payload["options"] = options

    effective_timeout = timeout if timeout is not None else _core.get_llm_timeout()
    try:
        body = _core._request_json(
            url=f"{host.rstrip('/')}/api/generate",
            method="POST",
            payload=payload,
            timeout=effective_timeout,
        )
    except urllib.error.HTTPError as error:
        error_body = error.read().decode("utf-8", errors="replace")
        # Provide a helpful message listing installed models when the requested model is absent.
        if error.code == 404 and "not found" in error_body.lower():
            available_models = []
            try:
                available_models = list_ollama_models(host=host, start_if_needed=False)
            except Exception:
                pass

            if available_models:
                available_text = ", ".join(available_models)
                raise RuntimeError(
                    f"Model '{model_name}' not found. Installed models: {available_text}"
                ) from error

        raise RuntimeError(f"Ollama HTTP error {error.code}: {error_body}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"Unable to reach Ollama at {host}: {error.reason}") from error
    except TimeoutError as error:
        raise RuntimeError(f"Ollama call timed out after {effective_timeout}s") from error
    except json.JSONDecodeError as error:
        raise RuntimeError("Ollama returned a non-JSON response") from error

    if "response" not in body:
        raise RuntimeError(f"Ollama response missing 'response' field: {body}")

    prompt_tokens           = body.get("prompt_eval_count", 0)
    completion_tokens       = body.get("eval_count", 0)
    eval_duration_ns        = body.get("eval_duration", 0)
    prompt_eval_duration_ns = body.get("prompt_eval_duration", 0)
    return OllamaCallResult(
        response=body["response"],
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        eval_duration_ns=eval_duration_ns,
        prompt_eval_duration_ns=prompt_eval_duration_ns,
    )


# ----------------------------------------------------------------------------------------------------
def call_ollama(
    model_name: str,
    prompt: str,
    host: str | None = None,
    num_ctx: int | None = None,
) -> str:
    """Convenience wrapper - returns the response text only. See call_ollama_extended for token counts."""
    return call_ollama_extended(model_name=model_name, prompt=prompt, host=host, num_ctx=num_ctx).response
