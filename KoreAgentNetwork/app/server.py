from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from KoreCommon.service_app import register_suite_shell_routes
from KoreCommon.suite_paths import get_suite_urls_map

from .config import SERVICE_KEY, SERVICE_LABEL
from .preflight import check_block, check_graph
from .runtime import NetworkBusy, fire_trigger, is_locked, report_progress, run_network, run_node, run_progress
from .templates import add_template, delete_template, list_templates
from .store import NetworkConflict, count_networks, create_network, delete_network, duplicate_network, list_networks, load_network, load_run_state, save_network, save_run_state, validate_network, validate_node


ROOT        = Path(__file__).resolve().parents[2]
UI_ROOT     = ROOT / "KoreUI" / "KoreAgentNetwork"
UI_ASSETS   = ROOT / "KoreUI" / "UIElements" / "assets"
app = FastAPI(title=SERVICE_LABEL, description="Visual, executable KoreStack processing networks")
register_suite_shell_routes(app, service_key=SERVICE_KEY, service_label=SERVICE_LABEL, ui_elements_assets_dir=UI_ASSETS)
app.mount("/static", StaticFiles(directory=str(UI_ROOT / "static")), name="koreagentnetwork-static")


class NetworkCreate(BaseModel):
    title: str = "Untitled network"


class NetworkBody(BaseModel):
    network: dict
    base_updated_at: str | None = None


class RunStateBody(BaseModel):
    run: dict | None = None
    edits: dict = {}


class TemplateBody(BaseModel):
    node: dict
    name: str = ""
    description: str = ""


class NodeRunBody(BaseModel):
    node: dict
    inputs: dict = {}
    network_id: str | None = None
    outputs: dict = {}


class ProgressBody(BaseModel):
    token: str
    message: str


class TriggerBody(BaseModel):
    token: str
    name: str
    payload: dict = {}
    outputs: dict = {}


class KoreCodePythonImportBody(BaseModel):
    content:      str
    node_label:   str = ""
    input_names:  list[str] = []
    input_values: dict = {}


class NetworkListResponse(BaseModel):
    networks: list[dict[str, Any]]


class NetworkResponse(BaseModel):
    network: dict[str, Any]


class TemplateListResponse(BaseModel):
    templates: list[dict[str, Any]]


class TemplateResponse(BaseModel):
    template: dict[str, Any]


class IdentifierResponse(BaseModel):
    deleted: str


class SavedStateResponse(BaseModel):
    saved: str


class NetworkRunResponse(BaseModel):
    run: dict[str, Any]


class NodeRunResponse(BaseModel):
    result: dict[str, Any]


def _korecode_import_url() -> str:
    korecode_ui_url = get_suite_urls_map().get("korecode")
    if not korecode_ui_url:
        raise HTTPException(status_code=503, detail="KoreCode is not configured in the suite URL map")
    return urljoin(f"{korecode_ui_url.rstrip('/')}/", "../api/imports/agent-network-python")


def _refuse_if_locked(network_id: str) -> None:
    if is_locked(network_id):
        raise HTTPException(status_code=409, detail="This network is running (run mode). It cannot be changed or deleted until the run finishes.")


@app.get("/status")
def status() -> dict:
    return {"ok": True, "available": True, "service": SERVICE_LABEL, "networks": count_networks()}


@app.get("/")
@app.get("/ui")
def ui() -> FileResponse:
    return FileResponse(UI_ROOT / "static" / "koreagentnetwork" / "index.html")


@app.get("/api/networks", response_model=NetworkListResponse)
def api_list_networks() -> dict:
    return {"networks": list_networks()}


@app.post("/api/networks", response_model=NetworkResponse)
def api_create_network(body: NetworkCreate) -> dict:
    return {"network": create_network(body.title)}


@app.get("/api/networks/{network_id}", response_model=NetworkResponse)
def api_get_network(network_id: str) -> dict:
    try:
        return {"network": load_network(network_id)}
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Network not found")


@app.put("/api/networks/{network_id}", response_model=NetworkResponse)
def api_save_network(network_id: str, body: NetworkBody) -> dict:
    _refuse_if_locked(network_id)
    network = dict(body.network)
    network["id"] = network_id
    try:
        return {"network": save_network(network, body.base_updated_at)}
    except NetworkConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/api/templates", response_model=TemplateListResponse)
def api_list_templates() -> dict:
    return {"templates": list_templates()}


@app.post("/api/templates", response_model=TemplateResponse)
def api_add_template(body: TemplateBody) -> dict:
    try:
        return {"template": add_template(body.node, body.name, body.description)}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.delete("/api/templates/{template_id}", response_model=IdentifierResponse)
def api_delete_template(template_id: str) -> dict:
    try:
        delete_template(template_id)
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Template not found")
    return {"deleted": template_id}


@app.post("/api/networks/{network_id}/duplicate", response_model=NetworkResponse)
def api_duplicate_network(network_id: str) -> dict:
    try:
        return {"network": duplicate_network(network_id)}
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Network not found")


@app.delete("/api/networks/{network_id}", response_model=IdentifierResponse)
def api_delete_network(network_id: str) -> dict:
    _refuse_if_locked(network_id)
    try:
        delete_network(network_id)
    except NetworkConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except (FileNotFoundError, ValueError):
        raise HTTPException(status_code=404, detail="Network not found")
    return {"deleted": network_id}


@app.get("/api/networks/{network_id}/state")
def api_get_run_state(network_id: str) -> dict:
    try:
        return load_run_state(network_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Network not found")


@app.put("/api/networks/{network_id}/state", response_model=SavedStateResponse)
def api_save_run_state(network_id: str, body: RunStateBody) -> dict:
    try:
        save_run_state(network_id, body.run, body.edits)
    except ValueError:
        raise HTTPException(status_code=404, detail="Network not found")
    return {"saved": network_id}


@app.post("/api/validate-node")
def api_validate_node(body: NodeRunBody) -> dict:
    """Single-block and Step runs respect the values edited in the data panel."""
    try:
        available = {key for key, value in body.inputs.items() if value is not None}
        issues = check_block(validate_node(body.node), available)
    except ValueError as exc:
        issues = [{"severity": "error", "message": str(exc)}]
    return {"issues": issues, "ok": not any(item["severity"] == "error" for item in issues)}


@app.post("/api/validate")
def api_validate(body: NetworkBody) -> dict:
    """Check the current editor draft without saving or running any blocks."""
    try:
        issues = check_graph(validate_network(body.network))
    except ValueError as exc:
        issues = [{"severity": "error", "message": str(exc)}]
    return {"issues": issues, "ok": not any(item["severity"] == "error" for item in issues)}


@app.post("/api/networks/{network_id}/run", response_model=NetworkRunResponse)
def api_run_network(network_id: str, scheduled: bool = False) -> dict:
    try:
        run = run_network(load_network(network_id), scheduled=scheduled)
        save_run_state(network_id, run, {})
        return {"run": run}
    except NetworkBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/api/run-node", response_model=NodeRunResponse)
def api_run_node(body: NodeRunBody) -> dict:
    try:
        node = validate_node(body.node)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    network = None
    if body.network_id:
        try:
            network = load_network(body.network_id)
        except (FileNotFoundError, ValueError):
            raise HTTPException(status_code=404, detail="Network not found")
    try:
        return {"result": run_node(node, body.inputs, network, body.outputs)}
    except NetworkBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/api/korecode/python-temp")
def api_create_korecode_python_temp(body: KoreCodePythonImportBody) -> dict:
    request = Request(
        _korecode_import_url(),
        data=json.dumps(body.model_dump()).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise HTTPException(status_code=502, detail=f"KoreCode could not create the temporary file: {detail}") from exc
    except URLError as exc:
        raise HTTPException(status_code=503, detail=f"KoreCode is unavailable: {exc.reason}") from exc
    except (TimeoutError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=502, detail=f"Invalid response while creating the KoreCode temporary file: {exc}") from exc

    path = str(payload.get("path") or "").strip()
    if not path:
        raise HTTPException(status_code=502, detail="KoreCode did not return the temporary file path")
    return {"path": path, "korecode_url": get_suite_urls_map()["korecode"]}


@app.get("/api/networks/{network_id}/progress")
def api_network_progress(network_id: str) -> dict:
    return run_progress(network_id)


@app.post("/api/internal/progress")
def api_internal_progress(body: ProgressBody) -> dict:
    try:
        report_progress(body.token, body.message)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"ok": True}


@app.post("/api/internal/trigger")
def api_internal_trigger(body: TriggerBody) -> dict:
    try:
        return fire_trigger(body.token, body.name, body.payload, body.outputs)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.get("/api/networks/{network_id}/locked")
def api_network_locked(network_id: str) -> dict:
    return {"locked": is_locked(network_id)}
