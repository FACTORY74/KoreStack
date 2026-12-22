"""KoreLLM HTTP adapter and request attribution."""
import json
import os
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urljoin

from KoreCommon.suite_paths import get_suite_urls_map
import llm_client_core as core


_origin = ContextVar("llm_origin", default=("KoreAgent", "", 1))
_url = ""
_config_lock = threading.Lock()
QUEUE_TIMEOUT = 900


def configure(standalone_host: str) -> None:
    """Select transport once, before the service starts any workers."""
    global _url
    if os.environ.get("KOREAGENT_STANDALONE") == "1":
        core.configure_host(standalone_host)
        _url = ""
        return
    url = get_suite_urls_map().get("korellm")
    if not url:
        raise RuntimeError("KoreLLM is missing from the suite service URLs")
    core.configure_host(urljoin(url, "/"))
    _url = core.get_active_host()
    core.register_hub_models("", "")


def enabled() -> bool:
    return bool(_url)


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
    return "KoreAgent", item["name"], 1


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
                raise RuntimeError(f"KoreLLM: {event['error']}")
            if "result" in event:
                return event["result"]
            if not isinstance(event.get("token"), str):
                raise RuntimeError("Missing KoreLLM stream token")
            on_token(event["token"])
    raise RuntimeError("KoreLLM stream ended without a result")


def request(path, method="GET", payload=None, timeout=10, on_token=None):
    url = f"{_url}/api/{path}"
    try:
        if on_token is not None:
            body = _stream(url, payload, timeout, on_token)
        else:
            body = core._request_json(url=url, method=method, payload=payload, timeout=timeout)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"KoreLLM HTTP {exc.code}: {detail}") from exc
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"KoreLLM {path}: {exc}") from exc
    if not isinstance(body, dict) or body.get("error"):
        raise RuntimeError(f"KoreLLM {path}: {body}")
    return body


def infer(kind, *, timeout=None, on_token=None, **fields):
    source, job, priority = _origin.get()
    timeout = timeout or core.get_llm_timeout()
    payload = dict(source=source, job=job[:200], priority=priority, kind=kind, timeout=timeout,
                   queue_timeout=QUEUE_TIMEOUT, stream=on_token is not None, **fields)
    core.log_to_session(f"[KoreLLM {kind}] {source} | priority={priority}")
    return request("inference", "POST", payload, QUEUE_TIMEOUT + timeout + 10, on_token)


def sync_config(config):
    """Mirror the hub's selected models, never publishing startup defaults."""
    with _config_lock:
        body = request("config")
        chat, decision = body.get("chat_model"), body.get("decision_model")
        if not isinstance(chat, str) or not chat or not isinstance(decision, str):
            raise RuntimeError("KoreLLM did not report a valid model configuration")
        provider = body.get("provider", "ollama")
        if provider != "ollama":
            decision = ""
        config.resolved_model = chat
        config.system_one_model = decision
        core.register_hub_models(chat, decision)
        return provider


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
        settings = request("config", timeout=1)
        provider = settings["provider"]
        status.update(backend=provider, host=settings["base_url"], model=settings["chat_model"],
                      system_one_model=settings.get("decision_model", "") if provider == "ollama" else "")
        if include_resident:
            snapshot = request("models", timeout=3)
            status["rows"] = [{"name": name} for name in snapshot["resident"]]
        status["llm_running"] = True
    except (RuntimeError, KeyError):
        # A stopped provider still needs a host so the launcher can start it.
        pass
    return status


def control(action, model, options=None, timeout=None):
    if action == "preload" and any(name.casefold() == model.casefold() for name in models("resident")):
        return
    body = request(f"models/{action}", "POST", {"model": model, "options": options or {}},
                   timeout=timeout or core.get_llm_timeout())
    if body.get("ok") is not True:
        raise RuntimeError(f"KoreLLM could not {action} {model}")
