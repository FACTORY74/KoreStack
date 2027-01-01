import copy

_LEGACY_WORKING_DATA_PREFIXES = ("dataset_", "scratchpad_")


def _is_legacy_working_data_tool(name: str) -> bool:
    return str(name or "").strip().lower().startswith(_LEGACY_WORKING_DATA_PREFIXES)


def _registered_tool_description(tool: dict) -> str:
    """Keep an active service-tool schema self-describing without copying the catalogue."""
    purpose = str(tool.get("purpose") or "").strip()
    service = str(tool.get("service") or "").strip()
    returns = str(tool.get("returns") or "").strip()
    detail = "; ".join(
        part for part in (
            f"service={service}" if service else "",
            f"returns={returns}" if returns else "",
        ) if part
    )
    summary = purpose
    return f"{summary}\n\n[{detail}]" if detail else summary


def local_tool_names(skills_payload: dict) -> set[str]:
    names: set[str] = set()
    for skill in skills_payload.get("skills", []):
        for function_sig in skill.get("functions", []):
            name = str(function_sig).split("(", 1)[0].strip()
            if name and not _is_legacy_working_data_tool(name):
                names.add(name)
    return names


def filter_local_payload(skills_payload: dict, allowed_names: set[str]) -> dict:
    filtered_skills: list[dict] = []
    for skill in skills_payload.get("skills", []):
        kept_functions: list[str] = []
        kept_param_descriptions: dict[str, dict[str, str]] = {}
        param_descriptions = skill.get("param_descriptions", {}) if isinstance(skill.get("param_descriptions"), dict) else {}
        for function_sig in skill.get("functions", []):
            name = str(function_sig).split("(", 1)[0].strip()
            if name in allowed_names:
                kept_functions.append(function_sig)
                if name in param_descriptions:
                    kept_param_descriptions[name] = param_descriptions[name]
        if not kept_functions:
            continue
        copied = copy.deepcopy(skill)
        copied["functions"] = kept_functions
        copied["param_descriptions"] = kept_param_descriptions
        filtered_skills.append(copied)
    return {**skills_payload, "skills": filtered_skills}
