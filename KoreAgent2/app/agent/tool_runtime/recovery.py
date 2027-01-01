import json


# ====================================================================================================
# MARK: REQUEST NORMALISATION (PUBLIC)
# ====================================================================================================
class ToolRequestNormalizationError(ValueError):
    """A narrow request adaptation could not be applied without changing intent."""


_TOOL_ARGUMENT_ALIASES: dict[str, dict[str, str]] = {
    # SavedSearch historically appears in agent prompts as "saved search name".  The
    # service contract intentionally remains strict and accepts only ``name``.
    "koredata_savedsearch_run": {
        "saved_search_name": "name",
    },
}

_WORKING_DATA_SAVE_AS_REPLACE_TOOLS = {
    "working_data_filter",
    "working_data_drop_where",
    "working_data_expand_full_text",
}


def tool_call_fingerprint(tool_call: dict) -> tuple[str, str]:
    """Compare argument values rather than provider-specific JSON formatting."""
    function  = tool_call.get("function", {})
    arguments = function.get("arguments", {})
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            pass
    return function.get("name", ""), json.dumps(arguments, sort_keys=True, ensure_ascii=False)


def _normalize_tool_argument_aliases(func_name: str, arguments: dict, note_parts: list[str]) -> dict:
    """Translate only documented, unambiguous aliases at the runtime boundary."""
    normalized_args = dict(arguments)
    for alias, canonical in _TOOL_ARGUMENT_ALIASES.get(func_name, {}).items():
        if alias not in normalized_args:
            continue

        alias_value = normalized_args[alias]
        if canonical in normalized_args:
            if normalized_args[canonical] != alias_value:
                raise ToolRequestNormalizationError(
                    f"{func_name} received conflicting `{canonical}` and `{alias}` values. "
                    f"Use only the canonical `{canonical}` argument."
                )
            del normalized_args[alias]
            note_parts.append(f"{func_name}: removed redundant `{alias}` alias for `{canonical}`")
            continue

        normalized_args[canonical] = normalized_args.pop(alias)
        note_parts.append(f"{func_name}: `{alias}` -> `{canonical}`")

    return normalized_args


def _normalize_working_data_storage_args(func_name: str, arguments: dict, note_parts: list[str]) -> dict:
    """Prefer an explicitly named destination over an incompatible in-place replacement."""
    normalized_args = dict(arguments)
    if (
        func_name in _WORKING_DATA_SAVE_AS_REPLACE_TOOLS
        and str(normalized_args.get("save_as") or "").strip()
        and normalized_args.get("replace") is True
    ):
        normalized_args["replace"] = False
        note_parts.append(f"{func_name}: set replace=False because save_as creates a new dataset")
    return normalized_args


def normalize_tool_request(func_name: str, arguments: dict | None) -> tuple[str, dict, str | None]:
    normalized_args = dict(arguments or {})
    normalized_name = func_name
    note_parts: list[str] = []
    if normalized_name == "assistant":
        nested_name = str(normalized_args.get("name") or "").strip()
        nested_args = normalized_args.get("arguments")
        if nested_name and isinstance(nested_args, dict):
            normalized_name = nested_name
            normalized_args = dict(nested_args)
            note_parts.append(f"assistant(...) -> {nested_name}(...)")
    # Handle model wrapping a tool call in its own function-call envelope:
    # e.g. get_page_links(id='functions.get_page_links', arguments={...})
    nested_args = normalized_args.get("arguments")
    if isinstance(nested_args, dict) and "id" in normalized_args and len(normalized_args) == 2:
        normalized_args = dict(nested_args)
        note_parts.append(f"{normalized_name}(id=..., arguments={{...}}) -> {normalized_name}(...)")
    normalized_args = _normalize_tool_argument_aliases(normalized_name, normalized_args, note_parts)
    normalized_args = _normalize_working_data_storage_args(normalized_name, normalized_args, note_parts)
    return normalized_name, normalized_args, "; ".join(note_parts) if note_parts else None


# ====================================================================================================
