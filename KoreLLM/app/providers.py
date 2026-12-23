"""Synchronous adapters for local Ollama and OpenAI-compatible servers."""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from contextlib import contextmanager, suppress
from urllib.parse import urlsplit

from . import call_log


def _provider(config):
    provider = config.get("provider")
    if provider not in ("ollama", "openai"):
        raise ValueError(f"Unsupported provider: {provider}")
    return provider


@contextmanager
def _connect(config, path, payload, timeout):
    url = config["base_url"].rstrip("/").removesuffix("/v1") + path
    call_log.record(provider_request={"url": url, "timeout": timeout, "body": payload})
    data = None if payload is None else json.dumps(payload, allow_nan=False).encode()
    target = urlsplit(url)
    if target.scheme not in ("http", "https") or not target.hostname:
        raise ValueError("Expected an HTTP provider URL")
    transport = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    connection = transport(target.hostname, target.port, timeout=timeout)
    deadline = time.monotonic() + timeout
    interrupted = threading.Event()
    timer = None
    try:
        connection.connect()
        sock = connection.sock
        if sock is None:
            raise RuntimeError("Provider connection unavailable")

        # A socket timeout alone resets on every read. Interrupt even a busy
        # stream at its absolute deadline, without releasing the slot early.
        def interrupt():
            # Windows can report our shutdown as an aborted connection before
            # the monotonic clock comparison observes the timer deadline.
            interrupted.set()
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

        timer = threading.Timer(max(0, deadline - time.monotonic()), interrupt)
        timer.daemon = True
        timer.start()
        if payload and payload.get("stream"):
            sock.settimeout(min(timeout, 180))
        connection.request("GET" if data is None else "POST", target.path, data, {"Content-Type": "application/json"})
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                detail = response.read().decode(errors="replace")
                call_log.record(provider_response={"http_status": response.status, "body": detail})
                raise RuntimeError(f"Provider HTTP {response.status}: {detail[:1024]}")
            yield response
            if interrupted.is_set() or time.monotonic() >= deadline:
                raise TimeoutError("Provider deadline exceeded")
    except (OSError, http.client.HTTPException, RuntimeError) as exc:
        if interrupted.is_set() or time.monotonic() >= deadline:
            raise TimeoutError(f"Provider reached the {timeout:g}s time limit") from exc
        if isinstance(exc, TimeoutError):
            raise TimeoutError("Provider stopped sending data") from exc
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError(f"Provider request failed: {exc}") from exc
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


def _object(data):
    try:
        body = json.loads(data)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Invalid provider JSON") from exc
    if not isinstance(body, dict):
        raise RuntimeError("Expected a provider JSON object")
    return body


def _decode(data, *, capture_response=False):
    try:
        body = _object(data)
    except RuntimeError:
        if capture_response:
            call_log.record(provider_response=data.decode(errors="replace"))
        raise
    if capture_response:
        call_log.record(provider_response=body)
    if body.get("error"):
        raise RuntimeError(f"Provider error: {body['error']}")
    return body


def _json(config, path, payload=None, timeout=10):
    with _connect(config, path, payload, timeout) as response:
        return _decode(response.read(), capture_response=True)


def _models(config, path, key):
    rows = _json(config, path).get(key)
    if not isinstance(rows, list):
        raise RuntimeError("Missing provider model list")
    names = []
    for row in rows:
        if not isinstance(row, dict):
            raise RuntimeError("Malformed provider model entry")
        name = row.get("id") if key == "data" else row.get("model") or row.get("name")
        if not isinstance(name, str) or not name.strip():
            raise RuntimeError("Missing provider model name")
        names.append(name)
    return names


def list_models(config: dict) -> list[str]:
    if _provider(config) == "openai":
        return _models(config, "/v1/models", "data")
    return _models(config, "/api/tags", "models")


def _require_ollama(config, operation):
    if _provider(config) != "ollama":
        raise NotImplementedError(f"The OpenAI API does not support {operation}")


def resident_models(config: dict) -> list[str]:
    _require_ollama(config, "listing resident models")
    return _models(config, "/api/ps", "models")


def preload(config: dict, model: str, options: dict) -> None:
    _require_ollama(config, "model preload")
    if model == config.get("decision_model") and model != config.get("chat_model"):
        infer(config, {"kind": "decision", "model": model, "state": "System One warmup.",
                       "questions": {"ready": {"type": "noul", "instructions": "Is the runtime available?"}}})
        return
    payload = {"model": model, "stream": False, "keep_alive": -1, "options": options}
    if _json(config, "/api/generate", payload, 300).get("done") is not True:
        raise RuntimeError("Ollama preload did not complete")


def unload(config: dict, model: str) -> None:
    _require_ollama(config, "model unload")
    payload = {"model": model, "prompt": "", "stream": False, "keep_alive": 0}
    if _json(config, "/api/generate", payload, 30).get("done") is not True:
        raise RuntimeError("Ollama unload did not complete")


def _images(images):
    if not isinstance(images, list) or not all(isinstance(i, str) and i.strip() for i in images):
        raise ValueError("Expected a list of inline images")
    return images


def _inline_data(url):
    header, _, data = url.partition(",")
    if not header.startswith("data:image/") or not header.endswith(";base64") or not data:
        raise ValueError("Only inline base64 images are supported")
    return data


def _message(message, native):
    result = dict(message)
    images = list(_images(result.pop("images", []) or []))
    content = result.get("content")
    if isinstance(content, list):
        text = []
        for part in content:
            if part["type"] == "image_url":
                data = _inline_data(part["image_url"]["url"])
                if native:
                    images.append(data)
            elif part["type"] == "text":
                text.append(part["text"])
            else:
                raise ValueError("Unsupported message content type")
        if native:
            result["content"] = "\n".join(text)
    if native:
        if images:
            result["images"] = images
        result.pop("tool_call_id", None)
        name = result.pop("name", None)
        if result["role"] == "tool" and name:
            result["tool_name"] = name
        if result.get("tool_calls"):
            calls = []
            for index, call in enumerate(result["tool_calls"]):
                function = call["function"]
                args = function.get("arguments", {})
                if isinstance(args, str):
                    args = json.loads(args)
                if not isinstance(args, dict):
                    raise ValueError("Expected tool arguments object")
                calls.append({"type": "function", "function": {
                    "index": index, "name": function["name"], "arguments": args}})
            result["tool_calls"] = calls
    elif images:
        parts = list(content) if isinstance(content, list) else [{"type": "text", "text": content or ""}]
        for image in images:
            mime = "jpeg" if image.startswith("/9j/") else "webp" if image.startswith("UklG") else "png"
            parts.append({"type": "image_url", "image_url": {"url": f"data:image/{mime};base64,{image}"}})
        result["content"] = parts
    return result


def _payload(request, native, stream):
    kind = request["kind"]
    options = request.get("options") or {}
    payload = {"model": request["model"], "stream": stream}
    if native:
        payload.update(options=options, keep_alive=request.get("keep_alive", -1),
                       think=request.get("think", False))
    else:
        for key in ("temperature", "top_p", "seed", "stop", "max_tokens", "frequency_penalty", "presence_penalty"):
            if key in options:
                payload[key] = options[key]
        if options.get("num_predict", 0) > 0:
            payload["max_tokens"] = options["num_predict"]
        if stream:
            payload["stream_options"] = {"include_usage": True}
    fmt = request.get("format")
    if fmt is not None:
        if fmt != "json" and not isinstance(fmt, dict):
            raise ValueError("Expected 'json' or a JSON schema")
        if native:
            payload["format"] = fmt
        elif fmt == "json":
            payload["response_format"] = {"type": "json_object"}
        else:
            payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "response", "schema": fmt}}
    if kind == "generate" and native:
        payload["prompt"] = request["prompt"]
        if request.get("images"):
            payload["images"] = _images(request["images"])
        return "/api/generate", payload
    if kind == "generate":
        messages = [{"role": "user", "content": request["prompt"], "images": request.get("images")}]
    else:
        messages = request["messages"]
    payload["messages"] = [_message(message, native) for message in messages]
    if request.get("tools"):
        payload["tools"] = request["tools"]
    return "/api/chat" if native else "/v1/chat/completions", payload


def _choice(body):
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise RuntimeError("Missing OpenAI completion choice")
    return choices[0]


def _tool_calls(calls, native):
    if not isinstance(calls, list):
        raise RuntimeError("Malformed tool calls")
    result = []
    for index, call in enumerate(calls):
        function = call.get("function") if isinstance(call, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str) or not function["name"].strip():
            raise RuntimeError("Missing tool function")
        args = function.get("arguments")
        if isinstance(args, dict):
            args = json.dumps(args, ensure_ascii=False)
        if not isinstance(args, str):
            raise RuntimeError("Malformed tool arguments")
        _object(args)
        call_id = f"ollama-{index}" if native else call.get("id")
        if not isinstance(call_id, str) or not call_id:
            raise RuntimeError("Missing tool call id")
        result.append({"type": "function", "id": call_id, "function": {"name": function["name"], "arguments": args}})
    return result


def _merge_tools(parts, calls):
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get("index"), int):
            raise RuntimeError("Missing streamed tool index")
        part = parts.setdefault(call["index"], {"id": "", "function": {"name": "", "arguments": ""}})
        function = call.get("function", {})
        if not isinstance(function, dict):
            raise RuntimeError("Malformed streamed tool function")
        if any(not isinstance(value, (str, type(None))) for value in
               (call.get("id"), function.get("name"), function.get("arguments"))):
            raise RuntimeError("Malformed streamed tool fragment")
        part["id"] += call.get("id") or ""
        for key in ("name", "arguments"):
            part["function"][key] += function.get(key) or ""


def _stream(response, native, generate, on_token):
    text, thinking, calls = [], [], []
    partial = []
    call_log.record(partial_stream=partial)
    parts, usage = {}, {}
    finish = None
    for line in response:
        line = line.strip()
        if not line:
            continue
        partial.append(line.decode(errors="replace"))
        if not native:
            if line.startswith((b":", b"event:", b"id:", b"retry:")):
                continue
            if not line.startswith(b"data:"):
                raise RuntimeError("Expected an OpenAI SSE event")
            line = line[5:].strip()
            if line == b"[DONE]":
                if not finish:
                    raise RuntimeError("Missing OpenAI stream finish reason")
                return {"usage": usage, "choices": [{"finish_reason": finish, "message": {
                    "content": "".join(text), "thinking": "".join(thinking),
                    "tool_calls": [parts[i] for i in sorted(parts)]}}]}
        body = _decode(line)
        if native:
            if body.get("done") is not True and ("response" if generate else "message") not in body:
                raise RuntimeError("Missing Ollama stream message")
            delta = body if generate else body.get("message", {})
        else:
            if body.get("usage") is not None:
                usage = body["usage"]
                if body.get("choices") == []:
                    continue
            choice = _choice(body)
            finish = choice.get("finish_reason") or finish
            delta = choice.get("delta", {})
        if not isinstance(delta, dict) or delta.get("role", "assistant") != "assistant":
            raise RuntimeError("Malformed stream message")
        token = delta.get("response" if native and generate else "content")
        if token is not None and not isinstance(token, str):
            raise RuntimeError("Non-text stream content")
        if token:
            text.append(token)
            if on_token is not None:
                on_token(token)
        thought = delta.get("thinking") or delta.get("reasoning_content")
        if thought:
            if not isinstance(thought, str):
                raise RuntimeError("Non-text stream reasoning")
            thinking.append(thought)
        tools = delta.get("tool_calls")
        if tools is not None:
            if not isinstance(tools, list):
                raise RuntimeError("Malformed streamed tool calls")
            if native:
                calls.extend(tools)
            else:
                _merge_tools(parts, tools)
        if native and body.get("done") is True:
            if generate:
                body["response"] = "".join(text)
                if thinking:
                    body["thinking"] = "".join(thinking)
            else:
                body["message"] = {**delta, "content": "".join(text), "thinking": "".join(thinking), "tool_calls": calls}
            return body
    raise RuntimeError("Provider stream ended before completion")


def _decision(config, request, timeout):
    _require_ollama(config, "System One decisions")
    questions = request.get("questions")
    if not isinstance(questions, dict) or not 1 <= len(questions) <= 64:
        raise ValueError("Expected 1 to 64 named questions")
    for name, definition in questions.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(definition, dict):
            raise ValueError("Invalid named question")
        kind = definition.get("type")
        instructions = definition.get("instructions")
        if kind not in ("choice", "score", "noul") or (kind != "noul" and "criteria" not in definition):
            raise ValueError("Invalid question type or missing criteria")
        if not isinstance(instructions, str) or not instructions.strip():
            raise ValueError("Missing question instructions")
    if not isinstance(request.get("state"), (str, dict, list)):
        raise ValueError("Missing or invalid decision state")
    payload = {"state": request["state"], "model": request["model"], "questions": questions,
               "keep_alive": request.get("keep_alive", -1)}
    if request.get("images"):
        payload["images"] = _images(request["images"])
    body = _json(config, "/v1/systemone", payload, timeout)
    answers = body.get("answers")
    if not isinstance(answers, dict) or any(not isinstance(answers.get(q), dict) or not answers[q] for q in questions):
        raise RuntimeError("Missing or malformed decision answers")
    return body


def _count(body, key):
    value = body.get(key, 0)
    if type(value) is not int or value < 0:
        raise RuntimeError(f"Invalid provider metric: {key}")
    return value


def infer(config: dict, request: dict, on_token=None) -> dict:
    """Return one normalized completion; a callback requests streamed text."""
    native = _provider(config) == "ollama"
    kind = request.get("kind")
    timeout = request.get("timeout") or 300
    started = time.monotonic()
    if kind == "decision":
        if on_token is not None:
            raise NotImplementedError("System One decisions cannot be streamed")
        body = _decision(config, request, timeout)
        message = {"content": json.dumps(body["answers"], ensure_ascii=False)}
        finish = "stop"
        usage, keys = body.get("usage", {}), ("input_tokens", "output_tokens")
    elif kind in ("chat", "generate"):
        # Observe Ollama progress even for callers that want one final JSON result.
        stream = native or on_token is not None
        path, payload = _payload(request, native, stream)
        if not stream:
            body = _json(config, path, payload, timeout)
        else:
            with _connect(config, path, payload, timeout) as response:
                body = _stream(response, native, kind == "generate", on_token)
                call_log.record(provider_response=body, partial_stream=None)
        if native:
            if body.get("done") is not True:
                raise RuntimeError("Incomplete Ollama response")
            message = body.get("message") if kind == "chat" else {"content": body.get("response")}
            finish = body.get("done_reason")
            usage, keys = body, ("prompt_eval_count", "eval_count")
        else:
            choice = _choice(body)
            message, finish = choice.get("message"), choice.get("finish_reason")
            usage, keys = body.get("usage", {}), ("prompt_tokens", "completion_tokens")
    else:
        raise ValueError(f"Unsupported inference kind: {kind}")
    if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
        raise RuntimeError("Missing or invalid assistant message")
    tools = message.get("tool_calls")
    calls = _tool_calls([] if tools is None else tools, native)
    text = message.get("content")
    if text is None and calls:
        text = ""
    if not isinstance(text, str) or (not text.strip() and not calls):
        raise RuntimeError("Missing provider response content")
    if not isinstance(usage, dict) or (finish is not None and not isinstance(finish, str)):
        raise RuntimeError("Malformed provider completion metadata")
    if finish == "tool_calls" and not calls:
        raise RuntimeError("Missing tool calls")
    if "model" in body and (not isinstance(body["model"], str) or not body["model"].strip()):
        raise RuntimeError("Invalid response model")
    prompt, completion = (_count(usage, key) for key in keys)
    duration = _count(body, "eval_duration")
    seconds = duration / 1e9 or time.monotonic() - started
    result = {
        "model": body.get("model") or request["model"],
        "message": {**message, "role": "assistant", "content": text, "tool_calls": calls},
        "response": text.strip() if kind == "chat" else text,
        "finish_reason": finish or ("tool_calls" if calls else "stop"),
        "prompt_tokens": prompt, "completion_tokens": completion,
        "tokens_per_second": completion / seconds if seconds else 0.0,
        "eval_duration_ns": duration, "prompt_eval_duration_ns": _count(body, "prompt_eval_duration"),
    }
    if kind == "decision":
        result["answers"] = body["answers"]
    return result
