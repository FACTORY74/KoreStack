from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

from KoreFile import Workspace, get_datauser_root
from KoreCommon import math_text
from .preflight import PLACEHOLDER, check_block, check_graph, execution_order as _execution_order, require_valid
from .templates import current_wiki_code
from .config import NODE_TIMEOUT_SECONDS, RUN_TIMEOUT_SECONDS, service_config, suite_services


_RUNNER = r'''
import ast
import json
import math
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

payload = json.loads(sys.stdin.read())
services = payload["services"]
payload_info = {"trigger": payload.get("trigger"), "origin": payload["origin"]}

def _url(service, path):
    if service not in services:
        raise ValueError("Unknown KoreStack service: " + str(service))
    suffix = str(path or "")
    if not suffix.startswith("/"):
        suffix = "/" + suffix
    return services[service].rstrip("/") + suffix

def _call(request, timeout, limit=180):
    try:
        with urllib.request.urlopen(request, timeout=min(max(float(timeout), 1), limit)) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise RuntimeError("HTTP " + str(exc.code) + " from " + request.full_url + ": " + detail) from None

def api_get(service, path, timeout=20):
    return _call(urllib.request.Request(_url(service, path), method="GET"), timeout)

def api_post(service, path, body=None, timeout=20):
    encoded = json.dumps(body if body is not None else {}).encode("utf-8")
    request = urllib.request.Request(_url(service, path), data=encoded, method="POST", headers={"Content-Type": "application/json"})
    return _call(request, timeout)

def _infer(model, timeout, **body):
    seconds = 900 if timeout is None else min(max(float(timeout), 1), 900)
    body.update(payload_info["origin"], model=str(model).strip(), timeout=seconds, queue_timeout=890)
    request = urllib.request.Request(_url("korellm", "/api/inference"), data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    return _call(request, 900 + seconds, limit=1800)

def llm_result(prompt, model="", timeout=None):
    return _infer(model, timeout, kind="chat", messages=[{"role": "user", "content": str(prompt)}])

def llm(prompt, model="", timeout=None):
    return llm_result(prompt, model=model, timeout=timeout)["response"]

def decide(question, state=None, model="", timeout=60):
    result = _infer(model, timeout, kind="decision", state={} if state is None else state,
                    questions={"verdict": {"type": "noul", "instructions": str(question)}})
    return float(result["answers"]["verdict"]["noul"])

judge = decide

def report_progress(message):
    info = payload_info.get("trigger")
    if not info:
        raise RuntimeError("Progress requires a saved network")
    body = json.dumps({"token": info["token"], "message": str(message)}).encode("utf-8")
    request = urllib.request.Request(info["progress_url"], data=body, headers={"Content-Type": "application/json"})
    _call(request, 5)

def trigger(name):
    info = payload_info.get("trigger")
    if not info:
        raise RuntimeError("trigger() is only available when the block runs inside a saved network")
    body = json.dumps({"token": info["token"], "name": str(name), "payload": {}, "outputs": namespace["outputs"]}, default=str).encode("utf-8")
    request = urllib.request.Request(info["url"], data=body, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=None) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError("trigger " + str(name) + " failed: " + exc.read().decode("utf-8", "replace")[:500]) from None
    if not result.get("ok"):
        raise RuntimeError("trigger " + str(name) + " failed: " + str(result.get("error") or "linked flow failed"))

# Isolated Python (-I) cannot see the suite packages by default. Only the
# parent supplies the library path. The node receives bound file operations.
sys.path.insert(0, payload["library_root"])
from KoreFile import Workspace
sys.path.pop(0)
files = Workspace(payload["root"])

def read_text(name):
    return files.read_text(name, encoding="utf-8-sig")

def write_text(name, text):
    files.write_text(name, str(text))

def append_text(name, text):
    files.append_text(name, str(text))

def read_json(name, default=None):
    if default is not None and not files.exists(name):
        return default
    return files.read_json(name)

def write_json(name, value):
    files.write_json(name, value)

def list_files(pattern="*", folder="."):
    # Network outputs historically use root-relative names.
    return [name[1:] for name in files.find(pattern, path=folder, recursive=False)]

def delete_file(name):
    if not files.is_file(name):
        return False
    files.delete(name)
    return True

ALLOWED_IMPORTS = {
    "datetime", "time", "calendar", "zoneinfo", "collections", "itertools", "functools", "operator",
    "statistics", "string", "textwrap", "html", "urllib.parse", "base64", "hashlib", "random", "decimal",
    "fractions", "csv", "uuid", "difflib", "copy", "heapq", "bisect", "enum", "dataclasses", "typing",
    "json", "math", "re", "unicodedata", "secrets", "numbers",
}
def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level != 0 or (name not in ALLOWED_IMPORTS and name.split(".")[0] not in ALLOWED_IMPORTS - {"urllib.parse"}):
        raise ImportError(f"import of '{name}' is not allowed; allowed modules: " + ", ".join(sorted(ALLOWED_IMPORTS)))
    return __import__(name, globals, locals, fromlist, level)
safe_builtins = {
    "__import__": safe_import,
    "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict, "enumerate": enumerate,
    "Exception": Exception, "TypeError": TypeError, "ValueError": ValueError,
    "filter": filter, "float": float, "int": int, "isinstance": isinstance, "len": len,
    "list": list, "map": map, "max": max, "min": min, "next": next, "iter": iter, "reversed": reversed,
    "range": range, "round": round, "repr": repr, "KeyError": KeyError, "IndexError": IndexError,
    "RuntimeError": RuntimeError, "StopIteration": StopIteration,
    "set": set, "sorted": sorted, "str": str, "sum": sum, "tuple": tuple, "zip": zip,
}
namespace = {
    "__builtins__": safe_builtins,
    "api_get": api_get,
    "open": files.open, "read_text": read_text, "write_text": write_text, "append_text": append_text,
    "read_json": read_json, "write_json": write_json, "exists": files.exists, "list_files": list_files, "delete_file": delete_file,
    "api_post": api_post,
    "trigger": trigger,
    "report_progress": report_progress,
    "decide": decide,
    "inputs": payload["inputs"],
    "judge": judge,
    "llm": llm,
    "llm_result": llm_result,
    "outputs": {},
    "NoValue": None,
    "json": json,
    "math": math,
    "re": re,
}
try:
    if "math_module" in payload:
        import runpy
        renderer = runpy.run_path(payload["math_module"])
        namespace.update(math_html=renderer["math_html"], math_json=renderer["math_json"])
    tree = ast.parse(payload["code"], "<KoreAgentNetwork node>")
    wrapper = ast.parse("def __node__():\n    pass")
    wrapper.body[0].body = tree.body or [ast.Pass()]
    ast.fix_missing_locations(wrapper)
    exec(compile(wrapper, "<KoreAgentNetwork node>", "exec"), namespace, namespace)
    namespace["__node__"]()
    outputs = namespace["outputs"]
    if not isinstance(outputs, dict):
        raise TypeError("outputs must remain a dictionary")
    print(json.dumps({"ok": True, "outputs": outputs}, default=str))
except Exception as exc:
    print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
'''



def _node_inputs(node: dict, incoming: dict[str, list[dict]], outputs: dict[str, dict]) -> dict:
    values = {port["name"]: port.get("default") for port in node["inputs"]}
    for edge in incoming[node["id"]]:
        if edge["source_node"] in outputs:
            values[edge["target_port"]] = outputs[edge["source_node"]].get(edge["source_port"])
    return values


def _child_environment() -> dict[str, str]:
    retained = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "HOME", "USERPROFILE", "TMP", "TEMP")
    environment = {key: os.environ[key] for key in retained if os.environ.get(key)}
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUTF8"] = "1"
    return environment


def _render_template(template: str, values: dict[str, Any]) -> str:
    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise ValueError(f"Missing input value for {{{name}}}")
        value = values[name]
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False)
    return PLACEHOLDER.sub(_replace, str(template or ""))


def _service_url(service: str, path: str) -> str:
    services = suite_services()
    if service not in services:
        raise ValueError(f"Unknown KoreStack service: {service}")
    suffix = str(path or "")
    if not suffix.startswith("/"):
        suffix = "/" + suffix
    return services[service].rstrip("/") + suffix


def _post_service_json(service: str, path: str, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    encoded = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        _service_url(service, path),
        data=encoded,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=max(1, min(float(timeout), NODE_TIMEOUT_SECONDS))) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or f"{service} returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"{service} is unavailable: {exc.reason}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"{service} returned an invalid response")
    return payload


def _infer(origin: dict, model: str, timeout: float, **fields) -> dict[str, Any]:
    seconds = min(timeout, 120 if fields["kind"] == "decision" else 900)
    waiting = min(900, max(1, timeout - seconds - 10))
    body = dict(origin, model=model, timeout=seconds, queue_timeout=waiting, **fields)
    return _post_service_json("korellm", "/api/inference", body, min(timeout, seconds + waiting + 10))


def _call_llm(prompt: str, model: str, timeout: float, origin: dict) -> dict[str, Any]:
    return _infer(origin, model, timeout, kind="chat", messages=[{"role": "user", "content": prompt}])


def _call_decision(question: str, state: dict[str, Any], model: str, timeout: float, origin: dict) -> dict[str, Any]:
    result = _infer(origin, model, timeout, kind="decision", state=state,
                    questions={"verdict": {"type": "noul", "instructions": question}})
    answers = result["answers"]
    verdict = answers.get("verdict") if isinstance(answers, dict) else None
    probability = float(verdict["noul"]) if isinstance(verdict, dict) and "noul" in verdict else None
    if probability is None:
        raise RuntimeError("System One response did not include verdict.noul")
    return {
        "probability": probability,
        "model": result.get("model"),
        "response": answers,
    }


def _execute_llm_node(node: dict, inputs: dict, timeout: float, origin: dict) -> dict[str, Any]:
    config = node.get("config") or {}
    prompt = _render_template(str(config.get("prompt_template") or ""), inputs)
    result = _call_llm(prompt, str(config.get("model") or "").strip(), timeout, origin)
    return {
        "ok": True,
        "outputs": {
            "response": result.get("response"),
            "prompt": prompt,
            "model": result.get("model"),
            "prompt_tokens": result.get("prompt_tokens"),
            "completion_tokens": result.get("completion_tokens"),
            "tokens_per_second": result.get("tokens_per_second"),
        },
    }


def _execute_agent2_node(node: dict, inputs: dict, timeout: float) -> dict:
    """One task per session. Never retry a submission that may have fired tools."""
    prompt = _render_template(node["config"]["prompt_template"], inputs).strip()
    if not prompt or prompt.startswith("/"):
        raise ValueError("Agent2 needs a non-empty task. Slash commands are disabled.")
    deadline = time.monotonic() + timeout
    session  = "network_" + uuid.uuid4().hex
    receipt  = _post_service_json("koreagent2", f"/api/sessions/{session}/prompt",
                                  {"prompt": prompt, "agent_version": 2}, min(timeout, 30))
    run_id = receipt.get("run_id")
    if not isinstance(run_id, str) or receipt.get("session_id") != session or not re.fullmatch(r"[\w-]+", str(run_id)):
        raise ValueError("Agent2 returned an invalid run receipt")
    url = _service_url("koreagent2", f"/api/runs/{run_id}/stream")
    reply = None
    # Read through the terminal event so the Agent2 server releases its stream queue.
    with urllib.request.urlopen(url, timeout=max(1, min(30, deadline - time.monotonic()))) as stream:
        for line in stream:
            if time.monotonic() >= deadline:
                raise ValueError(f"Timed out waiting for Agent2 run {run_id}. Check its status before retrying.")
            if not line.startswith(b"data:"):
                continue
            event = json.loads(line[5:])
            if not isinstance(event, dict) or event.get("run_id") != run_id:
                raise ValueError("Agent2 stream returned a different run")
            if event.get("type") in ("response", "error"):
                reply = event
            if event.get("type") == "done":
                break
    if not reply or reply["type"] == "error" or not str(reply.get("response") or "").strip():
        raise ValueError((reply or {}).get("message") or f"No response from Agent2 run {run_id}")
    return {"ok": True, "outputs": {
        "response": reply["response"], "prompt": prompt, "session_id": session, "run_id": run_id,
        "completion_tokens": reply.get("completion_tokens"), "elapsed_ms": reply.get("elapsed_ms"),
    }}


def _execute_judge_node(node: dict, inputs: dict, timeout: float, origin: dict) -> dict[str, Any]:
    config = node.get("config") or {}
    question = _render_template(str(config.get("question") or ""), inputs)
    result = _call_decision(question, inputs, str(config.get("model") or "").strip(), timeout, origin)
    probability = float(result["probability"])
    threshold = float(config.get("threshold", 0.7))
    return {
        "ok": True,
        "outputs": {
            "verdict": probability >= threshold,
            "probability": probability,
            "threshold": threshold,
            "question": question,
            "model": result.get("model"),
        },
    }


MAX_TRIGGER_CALLS = 50
_REGISTRY_LOCK = threading.Lock()
_CONTEXTS: dict[str, dict] = {}
_LOCKS: dict[str, int] = {}


def run_progress(network_id: str) -> dict:
    with _REGISTRY_LOCK:
        for context in reversed(_CONTEXTS.values()):
            if context["session"]["network"]["id"] == network_id:
                return {
                    "running": True,
                    "timeline": [dict(item) for item in context["session"]["timeline"]],
                    "node_id": context["node_id"],
                    "label": context["label"],
                    "message": context["message"],
                    "elapsed_seconds": int(time.monotonic() - context["started"]),
                }
    return {"running": False}


def report_progress(token: str, message: str) -> None:
    with _REGISTRY_LOCK:
        context = _CONTEXTS.get(token)
        if context is None:
            raise ValueError("Unknown or finished run token")
        context["message"] = message.strip()[:240]


class NetworkBusy(RuntimeError):
    """Raised when a network is already running."""


def is_locked(network_id: str) -> bool:
    with _REGISTRY_LOCK:
        return _LOCKS.get(network_id, 0) > 0


def _acquire(network_id: str) -> None:
    with _REGISTRY_LOCK:
        if network_id and _LOCKS.get(network_id, 0) > 0:
            raise NetworkBusy("This network is already running. Wait for it to finish.")
        _LOCKS[network_id] = _LOCKS.get(network_id, 0) + 1


def _release(network_id: str) -> None:
    with _REGISTRY_LOCK:
        _LOCKS[network_id] = _LOCKS.get(network_id, 1) - 1
        if _LOCKS[network_id] <= 0:
            del _LOCKS[network_id]


def _trigger_url() -> str:
    config = service_config()
    return f"http://{config['host']}:{config['port']}/api/internal/trigger"


def triggered_blocks(network: dict) -> set[str]:
    """Blocks that are trigger targets. They run only when a trigger reaches them."""
    return {item["target_node"] for item in network.get("triggers", []) if item.get("target_node")}


def _new_session(network: dict, outputs: dict | None = None) -> dict:
    timeout = network.get("run_timeout_seconds", RUN_TIMEOUT_SECONDS)
    return {
        "network":  network,
        "outputs":  dict(outputs or {}),
        "results":  {},
        "timeline": [],
        "deadline": time.monotonic() + timeout,
    }


def _flow_timeout(session: dict) -> float:
    """Per-block time limit, capped by what is left of the session's overall deadline."""
    remaining = session["deadline"] - time.monotonic()
    if remaining <= 0:
        raise ValueError("Network time limit reached")
    return min(NODE_TIMEOUT_SECONDS, remaining)


def _child_seconds(context: dict | None) -> float:
    """Seconds spent inside triggered flows, including flows still running."""
    if context is None:
        return 0.0
    now = time.monotonic()
    with context["lock"]:
        return context["child_seconds"] + sum(now - start for start in context["active"])


def _new_context(session: dict, node: dict) -> dict | None:
    if not session["network"]["id"] and not session["network"].get("triggers"):
        return None
    return {
        "session": session, "node_id": node["id"], "label": node["label"],
        "token": uuid.uuid4().hex, "started": time.monotonic(), "message": "",
        "child_seconds": 0.0, "active": [], "calls": [], "lock": threading.Lock(),
    }


def _run_block(session: dict, node: dict, node_inputs: dict, timeout: float) -> tuple[dict, float]:
    """Run one block inside a session, recording its result and outputs. Returns (record, child seconds)."""
    context = _new_context(session, node)
    started = time.monotonic()
    # Keep each invocation, even when a named exit calls the same block repeatedly.
    entry = dict(node_id=node["id"], label=node.get("label") or node["id"],
                 started_ms=time.time_ns() // 1_000_000, status="running")
    session["timeline"].append(entry)
    if context is not None:
        with _REGISTRY_LOCK:
            _CONTEXTS[context["token"]] = context
    try:
        if node.get("kind") in ("llm", "judge", "agent2"):
            require_valid(check_block(node, {k for k, v in node_inputs.items() if v is not None}))
        result = _execute_node(node, node_inputs, timeout, context)
    except subprocess.TimeoutExpired:
        result = {"ok": False, "error": f"Node exceeded its {timeout:.0f}s limit"}
    except (ValueError, RuntimeError, OSError) as exc:
        result = {"ok": False, "error": str(exc)}
    finally:
        if context is not None:
            with _REGISTRY_LOCK:
                _CONTEXTS.pop(context["token"], None)
    record: dict[str, Any] = {"inputs": node_inputs, "elapsed_seconds": round(time.monotonic() - started, 3)}
    if context is not None and context["calls"]:
        record["triggers"] = context["calls"]
    outputs = result.get("outputs") if result.get("ok") else None
    missing = [port["name"] for port in node["outputs"] if isinstance(outputs, dict) and port["name"] not in outputs]
    if not result.get("ok"):
        record.update(status="failed", error=str(result.get("error") or "Node failed"))
    elif not isinstance(outputs, dict):
        record.update(status="failed", error="Node did not return an outputs dictionary")
    elif missing:
        record.update(status="failed", error=f"Node did not set declared outputs: {', '.join(missing)}")
    else:
        record.update(status="completed", outputs=outputs)
        session["outputs"][node["id"]] = outputs
    entry.update(status=record["status"], elapsed_seconds=record["elapsed_seconds"])
    if "error" in record:
        entry["error"] = record["error"][:500]
    session["results"][node["id"]] = record
    return record, _child_seconds(context)


def _blocked_by(session: dict, node_id: str, incoming: dict[str, list[dict]]) -> list[str]:
    return [edge["source_node"] for edge in incoming[node_id] if session["results"].get(edge["source_node"], {}).get("status") != "completed"]


def _incoming(network: dict) -> dict[str, list[dict]]:
    incoming: dict[str, list[dict]] = defaultdict(list)
    for edge in network["edges"]:
        incoming[edge["target_node"]].append(edge)
    return incoming


def _run_flow(session: dict, node_id: str, payload: dict | None, timeout: float, ran: list[str], follow_next: bool = True) -> float:
    """Run a block, then follow its `next` exit unless the block already fired it. Other exits fire only when the block calls them. Returns child seconds."""
    network  = session["network"]
    node     = next(item for item in network["nodes"] if item["id"] == node_id)
    incoming = _incoming(network)
    node_inputs = _node_inputs(node, incoming, session["outputs"])
    unknown = sorted(set(payload or {}) - set(node_inputs))
    if unknown:
        raise ValueError(f"Block {node['label']} has no input named: {', '.join(unknown)}")
    node_inputs.update(payload or {})
    session["results"].pop(node_id, None)
    session["outputs"].pop(node_id, None)
    record, child_seconds = _run_block(session, node, node_inputs, timeout)
    ran.append(node_id)
    if record.get("status") != "completed":
        return child_seconds
    fired = {call["name"] for call in record.get("triggers", [])}
    for trigger in network.get("triggers", []):
        if not follow_next or trigger["source_node"] != node_id or trigger["name"] != "next" or not trigger.get("target_node") or trigger["name"] in fired:
            continue
        try:
            limit = _flow_timeout(session)
        except ValueError as exc:
            session["results"][trigger["target_node"]] = {"status": "skipped", "error": str(exc)}
            continue
        _run_flow(session, trigger["target_node"], None, limit, ran)
    return child_seconds


def fire_trigger(token: str, name: str, payload: dict, outputs: dict | None = None) -> dict[str, Any]:
    """Run the block a named exit points at, blocking until its flow finishes."""
    with _REGISTRY_LOCK:
        context = _CONTEXTS.get(token)
    if context is None:
        raise ValueError("Unknown or finished run token")
    session = context["session"]
    network = session["network"]
    trigger = next((item for item in network.get("triggers", []) if item["name"] == name and item["source_node"] == context["node_id"]), None)
    if trigger is None or not trigger.get("target_node"):
        raise ValueError(f"This block has no connected trigger named {name}")
    if not isinstance(payload, dict):
        raise ValueError("Trigger payload must be an object")
    if isinstance(outputs, dict) and outputs:
        # Publish what the block has set so far, so the target reads it through its connections.
        session["outputs"][context["node_id"]] = outputs
    limit = _flow_timeout(session)
    started = time.monotonic()
    with context["lock"]:
        if len(context["calls"]) + len(context["active"]) >= MAX_TRIGGER_CALLS:
            raise ValueError(f"A block may fire at most {MAX_TRIGGER_CALLS} triggers per run")
        context["active"].append(started)
    nodes = {node["id"]: node for node in network["nodes"]}
    ran: list[str] = []
    try:
        _run_flow(session, trigger["target_node"], payload, limit, ran)
    finally:
        elapsed = time.monotonic() - started
        with context["lock"]:
            context["active"].remove(started)
            context["child_seconds"] += elapsed
    elapsed = round(elapsed, 3)
    failed = next((session["results"].get(node_id, {}) for node_id in ran if session["results"].get(node_id, {}).get("status") != "completed"), None)
    with context["lock"]:
        context["calls"].append({"name": name, "target": trigger["target_node"], "ok": failed is None, "elapsed_seconds": elapsed})
    return {
        "ok":      failed is None,
        "status":  "completed" if failed is None else "failed",
        "error":   None if failed is None else failed.get("error"),
        "outputs": session["outputs"].get(trigger["target_node"], {}),
        "blocks":  {nodes[node_id]["label"]: session["outputs"][node_id] for node_id in ran if node_id in session["outputs"]},
    }


def _execute_node(node: dict, inputs: dict, timeout: float, context: dict | None = None) -> dict:
    kind = str(node.get("kind") or "python").strip().lower()
    session = context["session"] if context else {}
    title = session.get("network", {}).get("title") or "Network"
    label = node.get("label") or node.get("id") or kind
    origin = {"source": "KoreAgentNetwork", "job": f"{title} / {label}"[:200], "priority": session.get("priority", 2)}
    if kind == "agent2":
        return _execute_agent2_node(node, inputs, timeout)
    if kind == "llm":
        return _execute_llm_node(node, inputs, timeout, origin)
    if kind == "judge":
        return _execute_judge_node(node, inputs, timeout, origin)
    root    = Workspace(get_datauser_root()).root
    code    = current_wiki_code(node["code"])
    payload = {"code": code, "inputs": inputs, "services": suite_services(), "root": str(root),
               "library_root": str(Path(__file__).resolve().parents[2]), "origin": origin}
    if "math_html" in code or "math_json" in code:
        payload["math_module"] = math_text.__file__
    if context is not None:
        url = _trigger_url()
        payload["trigger"] = {"url": url, "token": context["token"], "progress_url": url.rsplit("/", 1)[0] + "/progress"}
    started = time.monotonic()
    process = subprocess.Popen(
        [sys.executable, "-I", "-c", _RUNNER],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, cwd=root, env=_child_environment(),
    )
    pending: str | None = json.dumps(payload)
    while True:
        try:
            stdout, stderr = process.communicate(input=pending, timeout=1)
            break
        except subprocess.TimeoutExpired:
            pending = None
            if time.monotonic() - started - _child_seconds(context) > max(1, timeout):
                process.kill()
                process.communicate()
                raise
    try:
        result = json.loads(stdout.strip())
    except json.JSONDecodeError:
        return {"ok": False, "error": (stderr or stdout or "Node produced no JSON result").strip()}
    if process.returncode != 0:
        return {"ok": False, "error": (stderr or "Python runner failed").strip()}
    return result if isinstance(result, dict) else {"ok": False, "error": "Node returned an invalid result"}


def run_node(node: dict, inputs: dict, network: dict | None = None, outputs: dict | None = None) -> dict[str, Any]:
    """Execute one block against explicit input values and return its result record.

    With a network and the current block outputs, the block may fire its triggers; the
    records of the triggered blocks come back under `triggered`.
    """
    network = network or {"id": "", "nodes": [], "edges": [], "triggers": []}
    # The block as shown on screen (unsaved code, edited inputs) replaces its saved copy for this run.
    network = {**network, "nodes": [node if item["id"] == node["id"] else item for item in network["nodes"]]}
    session = _new_session(network, outputs)
    network_id = session["network"]["id"]
    has_triggers = any(item["source_node"] == node["id"] for item in session["network"].get("triggers", []))
    if has_triggers:
        _acquire(network_id)
    try:
        if has_triggers:
            _run_flow(session, node["id"], {name: value for name, value in inputs.items() if name in {port["name"] for port in node["inputs"]}}, _flow_timeout(session), [], follow_next=False)
            record = session["results"][node["id"]]
        else:
            record, _ = _run_block(session, node, inputs, _flow_timeout(session))
    finally:
        if has_triggers:
            _release(network_id)
    triggered = {key: value for key, value in session["results"].items() if key != node["id"]}
    record["timeline"] = session["timeline"]
    if triggered:
        record["triggered"] = triggered
    return record


def run_network(network: dict, *, scheduled: bool = False) -> dict[str, Any]:
    """Execute every block in a validated network once, in dependency order."""
    _acquire(network["id"])
    try:
        return _run_network(network, scheduled=scheduled)
    finally:
        _release(network["id"])


def _run_network(network: dict, *, scheduled: bool = False) -> dict[str, Any]:
    started  = time.monotonic()
    excluded = 0.0
    order    = _execution_order(network)
    require_valid(check_graph(network, order=order))
    incoming = _incoming(network)
    session  = _new_session(network)
    session["priority"] = 3 if scheduled else 2
    results  = session["results"]
    timeout = network.get("run_timeout_seconds", RUN_TIMEOUT_SECONDS)
    session["deadline"] = started + timeout
    for node_id in order:
        if node_id in results:
            continue
        remaining = session["deadline"] - time.monotonic()
        if remaining <= 0:
            results[node_id] = {"status": "skipped", "error": "Network time limit reached"}
            continue
        blocked = _blocked_by(session, node_id, incoming)
        if blocked:
            results[node_id] = {"status": "blocked", "error": f"Upstream node did not complete: {', '.join(blocked)}"}
            continue
        excluded += _run_flow(session, node_id, None, min(NODE_TIMEOUT_SECONDS, remaining), [])
        session["deadline"] = started + excluded + timeout
    return {
        "ok":              all(result.get("status") == "completed" for result in results.values()),
        "network_id":      network["id"],
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "order":           order,
        "nodes":           results,
        "timeline":        session["timeline"],
    }
