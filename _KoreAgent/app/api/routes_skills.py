# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# routes skills module. This file groups related implementation behind a focused module boundary;
# callers use its types and functions instead of duplicating its local policy or mechanics.
# MARK: FUNCTIONS
# Primary types: SkillInvokeRequest.
# Function inventory:
# - _schema_type: Implements the  schema type operation for this module.
# - _placeholder_from_name: Implements the  placeholder from name operation for this module.
# - _example_from_schema: Implements the  example from schema operation for this module.
# - _json_safe: Implements the  json safe operation for this module.
# - register_skills_routes: Registers skills routes for this module.
# - _get_skills_payload_or_raise: Implements the  get skills payload or raise operation for this module.
# - _safe_read_workspace_file: Implements the  safe read workspace file operation for this module.
# - skills_catalog_get: Implements the skills catalog get operation for this module.
# - _ensure_provider: Implements the  ensure provider operation for this module.
# - skills_source_get: Implements the skills source get operation for this module.
# - skills_invoke_post: Implements the skills invoke post operation for this module.
# ====================================================================================================

from pathlib import Path
import json
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel
from agent_variant import AGENT2


class SkillInvokeRequest(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = {}


def _schema_type(schema: dict[str, Any] | None) -> str:
    if not isinstance(schema, dict):
        return ""
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        return str(schema_type[0] or "")
    return str(schema_type or "")


def _placeholder_from_name(name: str) -> Any:
    lowered = str(name or "").strip().lower()
    if "url" in lowered:
        return "https://example.com"
    if "path" in lowered or "file" in lowered:
        return "path/to/file.txt"
    if "query" in lowered or lowered == "q":
        return "example search"
    if "date" in lowered or "since" in lowered or "until" in lowered:
        return "2026-01-01"
    if "limit" in lowered or "count" in lowered or "max" in lowered or "offset" in lowered:
        return 20
    if "timeout" in lowered:
        return 15
    if lowered.startswith("is_") or lowered.startswith("has_") or "enabled" in lowered:
        return True
    if lowered.endswith("_ids") or lowered.endswith("_list") or lowered.endswith("_items"):
        return ["example"]
    return "example"


def _example_from_schema(schema: dict[str, Any] | None, prop_name: str = "") -> Any:
    if not isinstance(schema, dict):
        return _placeholder_from_name(prop_name)
    if "default" in schema and schema.get("default") is not None:
        return schema.get("default")
    enum_values = schema.get("enum")
    if isinstance(enum_values, list) and enum_values:
        return enum_values[0]
    for branch_key in ("anyOf", "oneOf"):
        branches = schema.get(branch_key)
        if isinstance(branches, list) and branches:
            for branch in branches:
                if isinstance(branch, dict) and str(branch.get("type", "")).lower() not in {"null", "none"}:
                    return _example_from_schema(branch, prop_name)
            return _example_from_schema(branches[0], prop_name)
    schema_type = _schema_type(schema).lower()
    if schema_type == "object" or (not schema_type and isinstance(schema.get("properties"), dict)):
        props = schema.get("properties")
        out: dict[str, Any] = {}
        if isinstance(props, dict):
            for key, value in props.items():
                out[str(key)] = _example_from_schema(value if isinstance(value, dict) else None, str(key))
        return out
    if schema_type == "array":
        items_schema = schema.get("items")
        return [_example_from_schema(items_schema if isinstance(items_schema, dict) else None, prop_name)]
    if schema_type == "integer":
        return 1
    if schema_type == "number":
        return 1.0
    if schema_type == "boolean":
        return True
    if schema_type == "string":
        schema_format = str(schema.get("format") or "").strip().lower()
        if schema_format in {"uri", "url"}:
            return "https://example.com"
        if "date" in schema_format:
            return "2026-01-01"
        return _placeholder_from_name(prop_name)
    return _placeholder_from_name(prop_name)


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def register_skills_routes(
    app,
    *,
    config_getter,
    workspace_root: Path,
    get_web_skills_enabled,
    filter_web_skills,
    build_tool_definitions,
    get_selected_tools,
    always_on_tool_names,
    skill_manager,
    build_catalog_gates,
    execute_tool_call,
) -> dict[str, object]:
    def _get_skills_payload_or_raise() -> dict[str, Any]:
        config = config_getter()
        if config is None:
            raise HTTPException(status_code=503, detail="KoreAgent config is not initialized")

        catalog_path = getattr(config, "skills_catalog_path", None)
        if catalog_path and Path(catalog_path).exists():
            # The catalog page is an inspection and invocation surface. It must
            # reflect the current file even when no orchestration run has yet
            # refreshed this long-lived API configuration object.
            from skills_catalog_builder import load_skills_payload

            current_mtime       = Path(catalog_path).stat().st_mtime
            config.skills_payload = load_skills_payload(Path(catalog_path))
            config.catalog_mtime  = current_mtime

        payload = config.skills_payload if isinstance(config.skills_payload, dict) else {}
        if not payload:
            raise HTTPException(status_code=503, detail="Skills payload is unavailable")
        if AGENT2:
            from KoreAgent2.catalogue import permitted_payload
            return permitted_payload(payload)
        return payload

    def _safe_read_workspace_file(path_text: str) -> tuple[str, str] | tuple[None, None]:
        candidate_text = str(path_text or "").strip()
        if not candidate_text:
            return None, None
        normalized = candidate_text.replace("\\", "/")
        if normalized.startswith("KoreStack/"):
            normalized = normalized.split("/", 1)[1]
        full_path = (workspace_root / normalized).resolve()
        if full_path != workspace_root and workspace_root not in full_path.parents:
            return None, None
        if not full_path.exists() or not full_path.is_file():
            return None, None
        return normalized, full_path.read_text(encoding="utf-8", errors="replace")

    @app.get("/api/skills/catalog")
    def skills_catalog_get() -> dict[str, Any]:
        payload = _get_skills_payload_or_raise()
        if not get_web_skills_enabled():
            payload = filter_web_skills(payload)
        from sessions.tool_catalog import filter_local_payload
        from sessions.tool_catalog import local_tool_names

        payload = filter_local_payload(payload, local_tool_names(payload))
        local_tool_defs = build_tool_definitions(payload)
        local_tool_map: dict[str, dict[str, Any]] = {}
        for tool_def in local_tool_defs:
            fn = tool_def.get("function", {}) if isinstance(tool_def, dict) else {}
            tool_name = str(fn.get("name") or "").strip()
            if tool_name:
                local_tool_map[tool_name] = fn

        selected = set() if AGENT2 else set(get_selected_tools()) | set(always_on_tool_names)
        providers: dict[str, dict[str, Any]] = {}
        entries: list[dict[str, Any]] = []

        def _ensure_provider(key: str, label: str, provider_type: str) -> None:
            if key in providers:
                return
            providers[key] = {"key": key, "label": label, "type": provider_type, "count": 0}

        for skill in payload.get("skills", []):
            is_system = bool(skill.get("is_system_skill"))
            provider_key = "local-system" if is_system else "local-user"
            provider_label = "KoreAgent System Skills" if is_system else "KoreAgent Skills"
            _ensure_provider(provider_key, provider_label, "local")
            module_path = str(skill.get("module") or "").strip()
            md_path = str(skill.get("relative_path") or "").strip()
            skill_name = str(skill.get("skill_name") or "").strip()
            purpose = str(skill.get("purpose") or "").strip()
            for function_sig in skill.get("functions") or []:
                tool_name = str(function_sig).split("(", 1)[0].strip()
                if not tool_name:
                    continue
                tool_meta = local_tool_map.get(tool_name, {})
                parameters_schema = tool_meta.get("parameters") if isinstance(tool_meta.get("parameters"), dict) else None
                entries.append(
                    {
                        "tool_name": tool_name,
                        "function_signature": str(function_sig),
                        "skill_name": skill_name,
                        "purpose": purpose,
                        "description": str(tool_meta.get("description") or purpose),
                        "origin": skill.get("origin", "local"),
                        "provider_key": provider_key,
                        "provider_label": provider_label,
                        "provider_type": "local",
                        "active": tool_name in selected,
                        "module_path": module_path,
                        "skill_md_path": md_path,
                        "call_type": "python" if module_path else "metadata",
                        "parameters_schema": parameters_schema,
                        "invoke_template": _example_from_schema(parameters_schema, tool_name) if parameters_schema else {},
                    }
                )
                providers[provider_key]["count"] += 1

        if AGENT2:
            from web_tools_state import unavailable_web_tools
            hidden = unavailable_web_tools(get_web_skills_enabled())
        for registered in skill_manager.list_tools():
            if AGENT2 and (registered.get("transport") != "http" or registered.get("skill_name") == "Tool Selection"):
                continue
            tool_name = str(registered.get("name") or "").strip()
            if AGENT2 and tool_name in hidden:
                continue
            if not tool_name or tool_name in local_tool_map:
                continue
            provider_label = str(registered.get("service_label") or registered.get("service") or "service")
            provider_key = f"service:{provider_label}"
            _ensure_provider(provider_key, provider_label, "service")
            parameters_schema = registered.get("parameters") if isinstance(registered.get("parameters"), dict) else None
            entries.append(
                {
                    "tool_name": tool_name,
                    "function_signature": f"{tool_name}(...)",
                    "skill_name": str(registered.get("skill_name") or ""),
                    "purpose": str(registered.get("purpose") or ""),
                    "description": str(registered.get("purpose") or ""),
                    "origin": "registered",
                    "provider_key": provider_key,
                    "provider_label": provider_label,
                    "provider_type": "service",
                    "active": tool_name in selected,
                    "module_path": "",
                    "skill_md_path": "",
                    "call_type": "service",
                    "parameters_schema": parameters_schema,
                    "invoke_template": _example_from_schema(parameters_schema, tool_name) if parameters_schema else {},
                }
            )
            providers[provider_key]["count"] += 1

        entries.sort(key=lambda item: (item.get("provider_label", ""), item.get("tool_name", "")))
        provider_rows = sorted(providers.values(), key=lambda item: item.get("label", ""))
        return {
            "providers": provider_rows,
            "entries": entries,
            "stats": {
                "provider_count": len(provider_rows),
                "entry_count": len(entries),
                "active_count": sum(1 for item in entries if item.get("active")),
            },
        }

    @app.get("/api/skills/source")
    def skills_source_get(tool_name: str, source_kind: str = "module") -> dict[str, Any]:
        payload = _get_skills_payload_or_raise()
        wanted_tool = str(tool_name or "").strip()
        kind = str(source_kind or "module").strip().lower()
        if kind not in {"module", "skill_md"}:
            raise HTTPException(status_code=400, detail="source_kind must be 'module' or 'skill_md'")

        for skill in payload.get("skills", []):
            function_sigs = skill.get("functions") or []
            if not any(str(sig).split("(", 1)[0].strip() == wanted_tool for sig in function_sigs):
                continue
            path_text = str(skill.get("module") if kind == "module" else skill.get("relative_path") or "").strip()
            rel_path, content = _safe_read_workspace_file(path_text)
            if rel_path is None:
                raise HTTPException(status_code=404, detail=f"No readable {kind} source available for tool '{wanted_tool}'")
            return {"tool_name": wanted_tool, "source_kind": kind, "path": rel_path, "content": content}

        raise HTTPException(status_code=404, detail=f"Tool '{wanted_tool}' not found in local skills payload")

    @app.post("/api/skills/invoke")
    def skills_invoke_post(body: SkillInvokeRequest) -> dict[str, Any]:
        payload = _get_skills_payload_or_raise()
        tool_name = str(body.tool_name or "").strip()
        if not tool_name:
            raise HTTPException(status_code=400, detail="tool_name is required")

        arguments = body.arguments if isinstance(body.arguments, dict) else {}
        catalog_gates = build_catalog_gates(payload)
        if AGENT2:
            from KoreAgent2.catalogue import Catalogue
            catalogue = Catalogue(payload, get_web_skills_enabled())
            active_all = catalogue.names
            if tool_name not in active_all:
                raise HTTPException(status_code=404, detail="Tool unavailable in KoreAgent2")
        else:
            active_all = set(catalog_gates.keys()) | {tool["name"] for tool in skill_manager.list_tools()} | set(always_on_tool_names)
        try:
            output = execute_tool_call(
                tool_name=tool_name,
                arguments=arguments,
                skills_payload=payload,
                user_prompt="",
                catalog_gates=catalog_gates,
                active_tool_names=active_all,
            )
            result_payload = output.to_dict() if hasattr(output, "to_dict") else dict(output)
            return {"ok": True, "tool_name": tool_name, "output": _json_safe(result_payload)}
        except Exception as exc:
            return {"ok": False, "tool_name": tool_name, "error": f"{exc.__class__.__name__}: {exc}"}

    return {
        "skills_catalog_get": skills_catalog_get,
        "skills_source_get":  skills_source_get,
        "skills_invoke_post": skills_invoke_post,
    }
