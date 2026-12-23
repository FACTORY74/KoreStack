"""Per-inference diagnostics. Capture provider data before completion validation."""
import json
import platform
import time
import zlib
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone


_current = ContextVar("provider_trace", default=None)
_runtime = {"python": platform.python_version(), "os": platform.system(),
            "release": platform.release(), "architecture": platform.machine()}


@contextmanager
def capture(trace):
    token = _current.set(trace)
    try:
        yield
    finally:
        _current.reset(token)


def record(**fields):
    trace = _current.get()
    if trace is not None:
        trace.update(fields)


def encode(data):
    return zlib.compress(json.dumps(data, ensure_ascii=True).encode(), level=1)


def _decode(data):
    return json.loads(zlib.decompress(data)) if data else {}


def _metric(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def metrics(trace, result):
    body = trace.get("provider_response")
    body = body if isinstance(body, dict) else {}
    usage = body.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    prompt = body.get("prompt_eval_count", usage.get("prompt_tokens", usage.get("input_tokens")))
    output = body.get("eval_count", usage.get("completion_tokens", usage.get("output_tokens")))
    return (_metric(result.get("prompt_tokens", prompt)), _metric(result.get("completion_tokens", output)))


def render(row):
    inputs = _decode(row["inputs"])
    outputs = _decode(row["outputs"])
    result = outputs.get("result", {})
    response = outputs.get("provider_response")
    body = response if isinstance(response, dict) else {}
    end = row["ended"] or time.time()
    started = row["started"]
    elapsed = end - started if started is not None else None
    duration = _metric(body.get("eval_duration")) or _metric(result.get("eval_duration_ns"))
    seconds = duration / 1e9 if duration else elapsed
    count = row["output_tokens"]
    speed = result.get("tokens_per_second")
    if speed is None and count is not None and seconds and seconds > 0:
        speed = count / seconds

    def timestamp(value):
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="milliseconds") if value else "-"

    def section(label, value):
        return f"\n--- {label} ---\n" + json.dumps(value, indent=2, ensure_ascii=False)

    lines = [
        f"KoreLLM call #{row['id']} | {row['status']} | {row['source']} | {row['job']}",
        f"Model: {row['model']} | {row['kind']} | P{row['priority']}",
        f"Queued: {timestamp(row['queued'])} | Started: {timestamp(started)} | Ended: {timestamp(row['ended'])}",
        section("Environment", inputs["environment"]),
        section("Effective request", inputs["request"]),
    ]
    # The provider usually receives the same long history, images and tools.
    # Spell out any translation, without printing identical content twice.
    wire = outputs.get("provider_request")
    if wire:
        same = [key for key, value in wire["body"].items() if key in inputs["request"]
                and inputs["request"][key] == value]
        lines.append(section("Provider request", {
            "url": wire["url"], "timeout": wire["timeout"], "unchanged_from_request": same,
            "additional_or_changed_fields": {key: value for key, value in wire["body"].items() if key not in same},
        }))
    for key, title in (("provider_response", "Provider response"), ("partial_stream", "Incomplete provider stream"),
                       ("error", "Error")):
        if outputs.get(key) is not None:
            lines.append(section(title, outputs[key]))
    if result:
        if response is None:
            lines.append(section("Result", result))
        else:
            lines.append(f"\nFinish reason: {result.get('finish_reason', 'unknown')}")
    wait = (started or end) - row["queued"]
    lines.extend(["\n--- Timing and usage ---",
                  f"Queue: {wait:.3f}s | Inference: {elapsed:.3f}s" if elapsed is not None else f"Queue: {wait:.3f}s",
                  f"Input tokens: {row['input_tokens'] if row['input_tokens'] is not None else 'unknown'} | "
                  f"Output tokens: {count if count is not None else 'unknown'}",
                  f"Tokens/s: {speed:.2f} ({'generation' if duration else 'wall time'})" if speed is not None
                  else "Tokens/s: unknown"])
    return "\n".join(lines).encode("utf-8", "backslashreplace").decode()


def inputs(request, settings):
    return encode({"request": request, "environment": {**_runtime, **settings}})
