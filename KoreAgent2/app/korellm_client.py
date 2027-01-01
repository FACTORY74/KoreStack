"""KoreLLM HTTP adapter and request attribution."""
import json
import math
import sys
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from KoreCommon.suite_paths import get_suite_urls_map


_origin: ContextVar[tuple[str, str, int]] = ContextVar("llm_origin", default=("KoreAgent2", "", 1))
_url = ""
_config_lock = threading.RLock()
QUEUE_TIMEOUT = 900
_active_model = ""
_active_system_one_model = ""
_active_num_ctx = 131072
_active_max_predict = 0
_llm_call_log_fn = None
_sampling = dict(temperature=0.8, temperature_enabled=False, seed=0, seed_enabled=False)


def configure() -> None:
    """Resolve only the suite gateway, never a model provider."""
    global _url, _active_model, _active_system_one_model, _active_max_predict
    url = get_suite_urls_map().get("korellm")
    if not url:
        raise RuntimeError("KoreLLM is missing from the suite service URLs")
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment or parsed.port == 0):
        raise ValueError("Invalid KoreLLM service URL")
    with _config_lock:
        _url = f"{parsed.scheme}://{parsed.netloc}"
        _active_model = _active_system_one_model = ""
        _active_max_predict = 0


def get_active_host() -> str:
    if not _url:
        configure()
    return _url


def register_llm_call_logger(fn):
    global _llm_call_log_fn
    _llm_call_log_fn = fn


def log_to_session(message: str) -> None:
    if _llm_call_log_fn is not None:
        try:
            _llm_call_log_fn(message)
            return
        except (OSError, ValueError) as exc:
            print(f"Session log failed: {exc}", file=sys.stderr)
    print(message, file=sys.stderr)


def register_session_config(model: str, num_ctx: int, max_predict: int | None = None) -> None:
    global _active_model, _active_num_ctx, _active_max_predict
    with _config_lock:
        _active_model = model
        _active_num_ctx = num_ctx
        if max_predict is not None:
            _active_max_predict = max_predict


def get_active_model() -> str:
    return _active_model


def get_active_system_one_model() -> str:
    return _active_system_one_model


def get_active_num_ctx() -> int:
    return _active_num_ctx


def get_active_max_predict() -> int:
    return _active_max_predict


def _enabled(value: object) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"} if isinstance(value, str) else bool(value)


def configure_sampling_options(temperature=0.8, temperature_enabled=False, seed=0, seed_enabled=False) -> None:
    global _sampling
    temperature = float(temperature)
    if not math.isfinite(temperature):
        raise ValueError("Temperature must be finite")
    _sampling = dict(temperature=temperature, temperature_enabled=_enabled(temperature_enabled),
                     seed=int(seed), seed_enabled=_enabled(seed_enabled))


def get_sampling_config() -> dict:
    return _sampling.copy()


def get_request_options(num_ctx: int | None = None) -> dict:
    sampling = get_sampling_config()
    options = {k: sampling[k] for k in ("temperature", "seed") if sampling[k + "_enabled"]}
    if num_ctx is not None:
        options["num_ctx"] = num_ctx
    return options


@contextmanager
def origin(source, job="", priority=1):
    token = _origin.set((source, job, priority))
    try:
        yield
    finally:
        _origin.reset(token)


def job_origin(item):
    if item["kind"] == "persistent":
        return "Persistent", item["name"].removeprefix("persistent_"), 4
    if item["kind"] == "koreconv":
        meta = item.get("metadata") or {}
        return meta.get("source", "KoreChat"), f"Event {meta.get('event_id', '')}", 1
    return "KoreAgent2", item["name"], 1


def _consume_log(body):
    if isinstance(body, dict):
        report = body.pop("call_log", None)
        if isinstance(report, str) and report:
            log_to_session(report)


def _stream(url, payload, timeout, on_token):
    request = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        for line in response:
            if not line.strip():
                continue
            event = json.loads(line)
            if not isinstance(event, dict):
                raise RuntimeError("Invalid KoreLLM stream event")
            if "error" in event:
                _consume_log(event)
                raise RuntimeError(f"KoreLLM: {event['error']}")
            if "result" in event:
                return event["result"]
            if not isinstance(event.get("token"), str):
                raise RuntimeError("Missing KoreLLM stream token")
            on_token(event["token"])
    raise RuntimeError("KoreLLM stream ended without a result")


class Deferred(RuntimeError):
    """The hub did not start a background call."""


def request(path, method="GET", payload=None, timeout=10, on_token=None):
    url = f"{get_active_host()}/api/{path}"
    try:
        if on_token is not None:
            body = _stream(url, payload, timeout, on_token)
        else:
            data = json.dumps(payload).encode() if payload is not None else None
            req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as response:
                body = json.load(response)
    except urllib.error.HTTPError as exc:
        with exc:
            detail = exc.read().decode("utf-8", errors="replace")
        if exc.code == 429 and (payload or {}).get("opportunistic"):
            raise Deferred("Waiting for spare KoreLLM capacity") from exc
        if path == "inference":
            try:
                failure = json.loads(detail)
            except ValueError:
                pass
            else:
                if isinstance(failure, dict) and "call_log" in failure:
                    _consume_log(failure)
                    detail = json.dumps(failure, ensure_ascii=False)
        raise RuntimeError(f"KoreLLM HTTP {exc.code}: {detail}") from exc
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"KoreLLM {path}: {exc}") from exc
    if path == "inference":
        _consume_log(body)
    if not isinstance(body, dict) or body.get("error"):
        raise RuntimeError(f"KoreLLM {path}: {body}")
    return body


def infer(kind, *, timeout=None, on_token=None, **fields):
    from agent.orchestration.selection import compact_log
    source, job, priority = _origin.get()
    payload = dict(source=source, job=job[:200], priority=priority, kind=kind,
                   queue_timeout=QUEUE_TIMEOUT, stream=on_token is not None, include_log=not compact_log.get(), **fields)
    if timeout is not None:
        payload["timeout"] = timeout
    result = request("inference", "POST", payload, QUEUE_TIMEOUT + (timeout or 900) + 10, on_token)
    if compact_log.get():
        log_to_session(f"[KoreLLM] call={result.get('call_id')} model={result.get('model')} "
                       f"input={result.get('prompt_tokens')} output={result.get('completion_tokens')}")
    return result


def sync_config(config):
    """Mirror the hub's selected models, never publishing startup defaults."""
    global _active_system_one_model
    with _config_lock:
        body = request("config?effective=true")
        chat, decision = body.get("chat_model"), body.get("decision_model")
        if not isinstance(chat, str) or not chat or not isinstance(decision, str):
            raise RuntimeError("KoreLLM did not report a valid model configuration")
        config.resolved_model = chat
        config.system_one_model = decision
        if "max_output_tokens" in body:
            config.max_predict = body["max_output_tokens"]
        register_session_config(chat, getattr(config, "num_ctx", _active_num_ctx), body.get("max_output_tokens"))
        _active_system_one_model = decision
        return body.get("provider")


def models(field="models"):
    names = request("models").get(field)
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise RuntimeError(f"KoreLLM did not report {field}")
    return names


def provider_status(*, include_resident=False):
    """KoreStack manages the provider URL, never the inference gateway itself."""
    status = {"backend": "unknown", "host": "", "model": "", "system_one_model": "", "llm_running": False}
    if include_resident:
        status["rows"] = []
    try:
        settings = request("config?effective=true", timeout=1)
        provider = settings["provider"]
        status.update(backend=provider, host=settings["base_url"], model=settings["chat_model"],
                      system_one_model=settings.get("decision_model", ""))
        if include_resident:
            snapshot = request("models", timeout=3)
            status["rows"] = [{"name": name} for name in snapshot["resident"]]
        status["llm_running"] = True
    except (RuntimeError, KeyError) as exc:
        status["error"] = str(exc)
    return status


@dataclass
class ChatCallResult:
    message: dict
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int
    tokens_per_second: float
    model: str = ""
    call_id: int | None = None

    @property
    def response(self) -> str:
        return (self.message.get("content") or "").strip()

    @property
    def tool_calls(self) -> list[dict]:
        return self.message.get("tool_calls") or []


def call_llm_chat(messages: list[dict], tools: list[dict] | None = None,
                  num_ctx: int | None = None, timeout: int | None = None, on_token=None,
                  response_format: dict | None = None) -> ChatCallResult:
    """Submit a chat turn using the model selected by KoreLLM."""
    body = infer("chat", messages=messages, tools=tools or [], format=response_format,
                 options=get_request_options(num_ctx if num_ctx is not None else get_active_num_ctx()),
                 timeout=timeout, on_token=on_token)
    if not isinstance(body.get("message"), dict):
        raise RuntimeError("KoreLLM chat response missing message")
    return ChatCallResult(
        message=body["message"], model=body["model"], call_id=body.get("call_id"),
        finish_reason=body.get("finish_reason") or "stop",
        prompt_tokens=int(body.get("prompt_tokens") or 0),
        completion_tokens=int(body.get("completion_tokens") or 0),
        tokens_per_second=float(body.get("tokens_per_second") or 0),
    )


def generate(prompt: str, num_ctx: int | None = None, timeout: int | None = None) -> str:
    body = infer("generate", prompt=prompt, options=get_request_options(num_ctx), timeout=timeout)
    if not isinstance(body.get("response"), str):
        raise RuntimeError("KoreLLM generation response missing text")
    return body["response"]


@dataclass(frozen=True)
class SystemOneCallResult:
    model: str
    answers: dict[str, dict[str, Any]]
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def usage(self) -> dict[str, int]:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}

    def as_dict(self) -> dict[str, Any]:
        return {"model": self.model, "answers": self.answers, "usage": self.usage}


def call_system_one(*, state: str | dict | list, questions: dict[str, dict[str, Any]],
                    images: list[str] | None = None, timeout: int | None = None) -> SystemOneCallResult:
    if not isinstance(questions, dict) or not 1 <= len(questions) <= 64:
        raise ValueError("System One requires one to 64 named questions")
    normalised = {}
    for name, definition in questions.items():
        name = str(name).strip()
        if not name or name in normalised:
            raise ValueError("System One question names must be distinct and non-empty")
        if not isinstance(definition, dict):
            raise ValueError(f"System One question '{name}' must be an object")
        kind = str(definition.get("type") or "").strip().lower()
        if kind not in {"choice", "score", "noul"}:
            raise ValueError(f"System One question '{name}' has unsupported type '{kind}'")
        instructions = definition.get("instructions")
        if not isinstance(instructions, str) or not instructions.strip():
            raise ValueError(f"System One question '{name}' requires instructions")
        if kind in {"choice", "score"} and "criteria" not in definition:
            raise ValueError(f"System One {kind} question '{name}' requires criteria")
        normalised[name] = definition
    if not isinstance(state, (str, dict, list)):
        raise ValueError("System One state must be a string, JSON object, or JSON array")
    if images is not None and (not isinstance(images, list) or not all(isinstance(i, str) and i.strip() for i in images)):
        raise ValueError("System One images must be a list of non-empty base64 strings")
    body = infer("decision", state=state, questions=normalised, images=images or [], timeout=timeout)
    if not isinstance(body.get("answers"), dict):
        raise RuntimeError("KoreLLM decision response missing answers")
    return SystemOneCallResult(model=body["model"], answers=body["answers"],
                               input_tokens=int(body.get("prompt_tokens") or 0),
                               output_tokens=int(body.get("completion_tokens") or 0))
