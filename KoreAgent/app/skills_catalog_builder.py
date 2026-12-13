# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Discovers all skill.md definition files and builds a consolidated JSON catalog for orchestration.
#
# Scans the skills directory recursively for skill.md files, summarises each one into a structured
# JSON record (skill name, module path, functions, inputs, outputs), then writes the full catalog
# as a machine-readable JSON file for runtime use. The orchestration layer uses the JSON catalog to
# build JSON Schema tool definitions sent to Ollama via /api/chat.
#
# Supports two summarisation modes:
#   - LLM-assisted: sends the skill.md text to an Ollama model and parses the JSON response.
#   - Local (--no-llm): deterministic regex/text extraction, used as a fallback or for CI.
#
# Usage:
#   python skills_catalog_builder.py
#   python skills_catalog_builder.py --no-llm
#   python skills_catalog_builder.py --skills-root /path/to/skills --output-json /path/to/output.json
#
# Related modules:
#   - llm_client.py    -- used for optional LLM-assisted summarisation
#   - orchestration.py    -- calls build_tool_definitions at runtime; consumes the catalog
# MARK: FUNCTIONS
# Function inventory:
# - _classify_local_skill: Implements the  classify local skill operation for this module.
# - _workspace_abspath: Implements the  workspace abspath operation for this module.
# - _load_module_from_path: Implements the  load module from path operation for this module.
# - _existing_callable_signatures: Implements the  existing callable signatures operation for this module.
# - parse_catalog_args: Parses catalog args for this module.
# - find_skill_files: Finds skill files for this module.
# - summarize_with_llm: Implements the summarize with llm operation for this module.
# - _parse_param_descriptions: Implements the  parse param descriptions operation for this module.
# - _parse_triggers: Implements the  parse triggers operation for this module.
# - _section_body: Implements the  section body operation for this module.
# - _extract_function_signatures: Implements the  extract function signatures operation for this module.
# - summarize_locally: Implements the summarize locally operation for this module.
# - summarize_skill: Implements the summarize skill operation for this module.
# - to_workspace_relative_path: Implements the to workspace relative path operation for this module.
# - normalize_summary: Normalizes summary for this module.
# - build_skills_payload: Builds skills payload for this module.
# - extract_first_json_object: Extracts first json object for this module.
# - _rebuild_skills_catalog_if_stale: Implements the  rebuild skills catalog if stale operation for this module.
# - load_skills_payload: Loads skills payload for this module.
# - _parse_python_default_literal: Implements the  parse python default literal operation for this module.
# - _python_type_to_json_schema: Implements the  python type to json schema operation for this module.
# - _parse_tool_signature: Implements the  parse tool signature operation for this module.
# - build_tool_definitions: Builds tool definitions for this module.
# - write_skills_catalog: Writes skills catalog for this module.
# - main: Starts this module's primary operation.
# ====================================================================================================


# ====================================================================================================
# MARK: IMPORTS
# ====================================================================================================
import argparse
import ast
import importlib.util
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from llm_client import call_ollama
from llm_client import ensure_ollama_running
from utils.workspace_utils import get_workspace_root


# ====================================================================================================
# MARK: CONSTANTS
# ====================================================================================================
SKILLS_SCHEMA_VERSION        = "1.0"
DEFAULT_SYSTEM_SKILLS_ROOT   = Path(__file__).resolve().parent / "system_skills"
DEFAULT_SKILLS_ROOT          = DEFAULT_SYSTEM_SKILLS_ROOT
DEFAULT_OUTPUT_FILE          = DEFAULT_SYSTEM_SKILLS_ROOT / "skills_catalog.json"
DEFAULT_SUMMARY_MODEL = "gpt-oss:20b"
_LOADED_PAYLOAD_CACHE: dict[tuple[str, float, int], dict] = {}
_TOOL_DEFS_CACHE: dict[str, list[dict]] = {}
_TOOL_DEFS_OBJ_CACHE: dict[int, list[dict]] = {}
_FRESHNESS_CHECK_CACHE: dict[str, tuple[float, float, int]] = {}
_FRESHNESS_CHECK_INTERVAL_SECONDS = 30.0


def _classify_local_skill(skill_md_path: Path | str) -> dict[str, object]:
    skill_path = Path(skill_md_path).resolve()
    is_system  = False
    try:
        skill_path.relative_to(DEFAULT_SYSTEM_SKILLS_ROOT.resolve())
        is_system = True
    except ValueError:
        is_system = False

    return {"is_system_skill": is_system}


def _workspace_abspath(module_path: str) -> Path:
    workspace_root = get_workspace_root()
    candidate = str(module_path).strip()
    if not candidate.endswith(".py"):
        candidate = f"{candidate}.py"
    return (workspace_root / candidate).resolve()


def _load_module_from_path(module_path: str):
    absolute_module_path = _workspace_abspath(module_path)
    if not absolute_module_path.exists():
        return None

    # Use the same canonical name as skill_executor so both loaders share the same module
    # object and module-level state (e.g. sandbox flags, caches) rather than getting separate
    # instances from two independent exec_module calls.
    dynamic_module_name = f"skill_module_{absolute_module_path.stem}_{abs(hash(str(absolute_module_path)))}"

    if dynamic_module_name in sys.modules:
        return sys.modules[dynamic_module_name]

    spec = importlib.util.spec_from_file_location(dynamic_module_name, absolute_module_path)
    if spec is None or spec.loader is None:
        return None

    module = importlib.util.module_from_spec(spec)
    sys.modules[dynamic_module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(dynamic_module_name, None)
        return None
    return module



def _existing_callable_signatures(functions: list[str], module_path: str) -> list[str]:
    if not module_path:
        return functions

    module = _load_module_from_path(module_path)
    if module is None:
        return functions

    filtered: list[str] = []
    for function_sig in functions:
        func_name = str(function_sig).split("(", 1)[0].strip()
        if func_name and hasattr(module, func_name):
            filtered.append(function_sig)
    return filtered


# ====================================================================================================
# MARK: CLI
# ====================================================================================================
def parse_catalog_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build JSON summary catalog for all skills.")
    parser.add_argument("--skills-root", default=str(DEFAULT_SKILLS_ROOT), help="Root folder containing skills.")
    parser.add_argument("--output-json", default=str(DEFAULT_OUTPUT_FILE), help="Output JSON catalog file.")
    parser.add_argument("--model", default=DEFAULT_SUMMARY_MODEL, help="Ollama model used for LLM summarization.")
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Skip LLM calls and use local deterministic extraction only.",
    )
    parser.add_argument(
        "--num-ctx",
        type=int,
        default=131072,
        help="Context window for summary LLM calls (ignored with --no-llm).",
    )
    return parser.parse_args()


# ----------------------------------------------------------------------------------------------------
def find_skill_files(skills_root: Path) -> list[Path]:
    found = list(skills_root.rglob("skill.md"))
    if DEFAULT_SYSTEM_SKILLS_ROOT.exists() and DEFAULT_SYSTEM_SKILLS_ROOT.resolve() != skills_root.resolve():
        found.extend(DEFAULT_SYSTEM_SKILLS_ROOT.rglob("skill.md"))
    return sorted(path for path in found if path.parent.name not in {"Datasets", "Scratchpad"})


# ----------------------------------------------------------------------------------------------------
def summarize_with_llm(skill_md_path: Path, model_name: str, num_ctx: int) -> dict | None:
    skill_text = skill_md_path.read_text(encoding="utf-8")

    prompt = (
        "You are summarizing a software skill definition file.\n"
        "Return ONLY a single JSON object with this schema and no extra keys:\n"
        "{\n"
        '  "skill_name": "string",\n'
        '  "relative_path": "string",\n'
        '  "purpose": "string",\n'
        '  "module": "string",\n'
        '  "functions": ["string"],\n'
        '  "inputs": ["string"],\n'
        '  "outputs": ["string"]\n'
        "}\n"
        f"relative_path must be exactly: {skill_md_path.as_posix()}\n"
        "If any section is missing, infer conservatively from the file text.\n"
        "Skill file text:\n"
        f"{skill_text}"
    )

    llm_response = call_ollama(model_name=model_name, prompt=prompt, num_ctx=num_ctx)
    try:
        return json.loads(extract_first_json_object(llm_response))
    except (RuntimeError, json.JSONDecodeError):
        return None


# ----------------------------------------------------------------------------------------------------
def _parse_param_descriptions(skill_text: str) -> dict[str, dict[str, str]]:
    # Returns {func_name: {param_name: description_string}} parsed from the ## Parameters section.
    # Each ### heading identifies a function; bullet lines beneath it map param names to descriptions.
    result: dict[str, dict[str, str]] = {}
    params_match = re.search(r"##\s+Parameters\s*\n(.*?)(?=\n##\s|\Z)", skill_text, re.DOTALL | re.IGNORECASE)
    if not params_match:
        return result
    section = params_match.group(1)
    blocks  = re.split(r"\n(?=###\s)", "\n" + section)
    for block in blocks:
        block = block.strip()
        if not block.startswith("###"):
            continue
        first_nl  = block.find("\n")
        heading   = block[:first_nl].strip() if first_nl > 0 else block
        body      = block[first_nl:] if first_nl > 0 else ""
        func_match = re.match(r"###\s+`?([A-Za-z_][A-Za-z0-9_]*)\s*[\(`]", heading)
        if not func_match:
            continue
        func_name  = func_match.group(1)
        param_dict: dict[str, str] = {}
        for line in body.splitlines():
            pm = re.match(r"\s*-\s+`([A-Za-z_][A-Za-z0-9_]*)`\s*(?:\*[^*]*\*\s*)?-\s+(.*)", line)
            if pm:
                param_dict[pm.group(1)] = pm.group(2).strip()
        if param_dict:
            result[func_name] = param_dict
    return result


# ----------------------------------------------------------------------------------------------------
def _parse_triggers(skill_text: str) -> list[str]:
    # Extract trigger phrases from the ## Triggers section body.
    # When a bullet contains backtick-quoted items (possibly comma-separated), each quoted
    # phrase is extracted individually. Plain-text bullets are taken as-is after stripping
    # the leading "- " marker. Either way, the "Invoke this skill when..." descriptor line
    # is excluded since it is a header, not a trigger phrase.
    triggers: list[str] = []
    block_match = re.search(r"##\s+Triggers\s*\n(.*?)(?=\n##\s|\Z)", skill_text, re.DOTALL | re.IGNORECASE)
    if not block_match:
        return triggers
    for line in block_match.group(1).splitlines():
        bullet_match = re.match(r"\s*-\s+(.*)", line)
        if not bullet_match:
            continue
        content = bullet_match.group(1).strip()
        if content.lower().startswith("invoke this skill"):
            continue
        backtick_phrases = re.findall(r"`([^`]+)`", content)
        if backtick_phrases:
            triggers.extend(backtick_phrases)
        elif content:
            triggers.append(content)
    return triggers


def _section_body(skill_text: str, heading: str) -> str:
    match = re.search(rf"##\s+{re.escape(heading)}\s*\n(.*?)(?=\n##\s|\Z)", skill_text, re.DOTALL | re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _extract_function_signatures(skill_text: str, module: str) -> list[str]:
    interface_body = _section_body(skill_text, "Interface")
    if not interface_body:
        interface_body = skill_text
    candidates = re.findall(r"`([A-Za-z_][A-Za-z0-9_]*\([^`]*\))`", interface_body)
    filtered: list[str] = []
    for sig in candidates:
        parsed = _parse_tool_signature(sig)
        if parsed is None:
            continue
        name, params = parsed
        if sig.endswith("(...)"):
            continue
        if params:
            filtered.append(sig)
        else:
            filtered.append(f"{name}()")
    deduped = list(dict.fromkeys(filtered))
    return _existing_callable_signatures(deduped, module)


# ----------------------------------------------------------------------------------------------------
def summarize_locally(skill_md_path: Path) -> dict:
    # utf-8-sig strips the BOM if present, otherwise behaves like utf-8.
    skill_text = skill_md_path.read_text(encoding="utf-8-sig")
    lines      = [line.strip() for line in skill_text.splitlines() if line.strip()]

    # Use the first Markdown heading as the skill title, falling back to the parent directory name.
    title = next((line.lstrip("# ").strip() for line in lines if line.startswith("#")), skill_md_path.parent.name)
    purpose = _section_body(skill_text, "Purpose") or _section_body(skill_text, "Overview")

    # Extract the module path. Handles two formats:
    #   - Bullet:  "- Module: `path`"
    #   - Heading: "## Module\n`path`"
    module = ""
    module_match = re.search(r"-\s*Module:\s*`([^`]+)`", skill_text)
    if module_match:
        module = module_match.group(1)
    else:
        heading_match = re.search(r"##\s+Module\s*\n+`([^`]+)`", skill_text)
        if heading_match:
            module = heading_match.group(1)

    functions = _extract_function_signatures(skill_text, module)

    summary = {
        "skill_name":              title,
        "relative_path":           skill_md_path.as_posix(),
        "purpose":                 purpose,
        "module":                  module,
        "functions":               functions,
        "param_descriptions":      _parse_param_descriptions(skill_text),
    }
    return summary


# ----------------------------------------------------------------------------------------------------
def summarize_skill(skill_md_path: Path, use_llm: bool, model_name: str, num_ctx: int) -> dict:
    summary: dict | None = None
    if use_llm:
        try:
            llm_summary = summarize_with_llm(skill_md_path=skill_md_path, model_name=model_name, num_ctx=num_ctx)
            if isinstance(llm_summary, dict):
                summary = llm_summary
        except Exception as exc:
            print(f"[catalog] LLM summarise failed for {skill_md_path.name}: {exc}")

    if summary is None:
        summary = summarize_locally(skill_md_path=skill_md_path)
    elif "param_descriptions" not in summary:
        # LLM path does not produce param_descriptions or triggers - overlay from local parse.
        skill_text = skill_md_path.read_text(encoding="utf-8-sig")
        summary["param_descriptions"] = _parse_param_descriptions(skill_text)
        if "triggers" not in summary:
            summary["triggers"] = _parse_triggers(skill_text)

    return summary


# ----------------------------------------------------------------------------------------------------
def to_workspace_relative_path(path: Path) -> str:
    workspace_root = Path(__file__).resolve().parent.parent
    try:
        return path.resolve().relative_to(workspace_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


# ----------------------------------------------------------------------------------------------------
def normalize_summary(summary: dict, skill_md_path: Path) -> dict:
    normalized = dict(summary)
    normalized["relative_path"] = to_workspace_relative_path(skill_md_path)
    normalized.update(_classify_local_skill(skill_md_path))

    normalized.setdefault("param_descriptions", {})
    for field_name in ["functions"]:
        field_value = normalized.get(field_name, [])
        if isinstance(field_value, list):
            normalized[field_name] = list(dict.fromkeys(str(item).strip() for item in field_value if str(item).strip()))
        elif isinstance(field_value, str) and field_value.strip():
            normalized[field_name] = [field_value.strip()]
        else:
            normalized[field_name] = []

    return normalized


def build_skills_payload(
    skills_root: Path,
    use_llm: bool = False,
    model_name: str = "",
    num_ctx: int = 0,
) -> dict:
    skill_files = find_skill_files(skills_root)
    summaries = []
    unresolved_function_skills = []
    for skill_file in skill_files:
        summary = normalize_summary(
            summarize_skill(skill_file, use_llm=use_llm, model_name=model_name, num_ctx=num_ctx),
            skill_file,
        )
        declared_functions = _extract_function_signatures(
            skill_file.read_text(encoding="utf-8-sig"),
            "",
        )
        if declared_functions and not summary.get("functions"):
            unresolved_function_skills.append(str(summary.get("relative_path") or skill_file))
        summaries.append(summary)
    missing_modules = [
        str(summary.get("relative_path") or "<unknown skill>")
        for summary in summaries
        if summary.get("functions") and not str(summary.get("module") or "").strip()
    ]
    if missing_modules:
        raise RuntimeError(
            "Skills that declare functions must declare a Module path: "
            + ", ".join(missing_modules)
        )
    if unresolved_function_skills:
        raise RuntimeError(
            "Skill functions could not be resolved from their declared Module path: "
            + ", ".join(unresolved_function_skills)
        )
    return {
        "schema_version": SKILLS_SCHEMA_VERSION,
        "skills_root": to_workspace_relative_path(skills_root),
        "skills": summaries,
    }


# ====================================================================================================
# MARK: CATALOG LOADING
# ====================================================================================================
def extract_first_json_object(text: str) -> str:
    """Extract the first complete JSON object from *text*, raising RuntimeError if none found."""
    start_index = text.find("{")
    if start_index < 0:
        raise RuntimeError("No JSON object found in provided text")

    depth     = 0
    in_string = False
    escaped   = False

    for index in range(start_index, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start_index : index + 1]

    raise RuntimeError("Failed to parse a complete JSON object from text")


# ----------------------------------------------------------------------------------------------------
def _rebuild_skills_catalog_if_stale(catalog_path: Path) -> None:
    """Rebuild the runtime JSON catalog when any skill.md is newer than the catalog."""
    skills_root = catalog_path.parent
    cache_path  = str(catalog_path.resolve())
    now         = time.monotonic()
    try:
        catalog_stat = catalog_path.stat()
        cached       = _FRESHNESS_CHECK_CACHE.get(cache_path)
        if (
            cached is not None
            and now - cached[0] < _FRESHNESS_CHECK_INTERVAL_SECONDS
            and cached[1:] == (catalog_stat.st_mtime, catalog_stat.st_size)
        ):
            return
    except OSError:
        pass

    if not catalog_path.exists():
        needs_rebuild = True
    else:
        summary_mtime = catalog_path.stat().st_mtime
        skill_files   = find_skill_files(skills_root)

        # Detect a count mismatch first - catches deleted skill folders where no
        # remaining file has a newer mtime than the catalog.
        needs_rebuild = False
        try:
            existing = json.loads(catalog_path.read_text(encoding="utf-8-sig"))
            if len(existing.get("skills", [])) != len(skill_files):
                needs_rebuild = True
        except Exception:
            needs_rebuild = True

        if not needs_rebuild:
            for sf in skill_files:
                if sf.stat().st_mtime > summary_mtime:
                    needs_rebuild = True
                    break
                try:
                    skill_text = sf.read_text(encoding="utf-8-sig")
                except Exception:
                    continue
                module_match = re.search(r"-\s*Module:\s*`([^`]+)`", skill_text)
                if not module_match:
                    module_match = re.search(r"##\s+Module\s*\n+`([^`]+)`", skill_text)
                if not module_match:
                    continue
                try:
                    module_path = _workspace_abspath(module_match.group(1))
                except Exception:
                    continue
                if module_path.exists() and module_path.stat().st_mtime > summary_mtime:
                    needs_rebuild = True
                    break

    if not needs_rebuild:
        stat = catalog_path.stat()
        _FRESHNESS_CHECK_CACHE[cache_path] = (now, stat.st_mtime, stat.st_size)
        return

    payload = build_skills_payload(skills_root, use_llm=False, model_name="", num_ctx=0)
    write_skills_catalog(payload, catalog_path)
    stat = catalog_path.stat()
    _FRESHNESS_CHECK_CACHE[cache_path] = (now, stat.st_mtime, stat.st_size)


# ----------------------------------------------------------------------------------------------------
def load_skills_payload(catalog_path: Path) -> dict:
    """Load the skills catalog payload from a JSON catalog path."""
    catalog_path = Path(catalog_path)
    if catalog_path.is_dir():
        catalog_path = catalog_path / DEFAULT_OUTPUT_FILE.name

    _rebuild_skills_catalog_if_stale(catalog_path)
    stat = catalog_path.stat()
    cache_key = (str(catalog_path.resolve()), stat.st_mtime, stat.st_size)
    cached = _LOADED_PAYLOAD_CACHE.get(cache_key)
    if cached is not None:
        return cached
    payload = json.loads(catalog_path.read_text(encoding="utf-8-sig"))
    indexed_skills = payload.get("skills", []) if isinstance(payload, dict) else []
    if indexed_skills and all(isinstance(item, dict) and item.get("catalog_file") for item in indexed_skills):
        payload["skills"] = [
            json.loads((catalog_path.parent / str(item["catalog_file"])).read_text(encoding="utf-8-sig"))
            for item in indexed_skills
        ]
    workspace_root = Path(__file__).resolve().parent.parent
    for skill in payload.get("skills", []):
        relative_path = str(skill.get("relative_path", "")).strip()
        skill_path    = (workspace_root / relative_path).resolve() if relative_path else workspace_root
        skill.update(
            {
                key: value
                for key, value in _classify_local_skill(skill_path).items()
                if key not in skill
            }
        )
    _LOADED_PAYLOAD_CACHE.clear()
    _LOADED_PAYLOAD_CACHE[cache_key] = payload
    return payload


# ====================================================================================================
# MARK: TOOL DEFINITIONS
# ====================================================================================================
# _CLEAN_SIG_RE: rejects signatures containing <placeholders> or \n-style escape sequences.
# Quoted string defaults (date="") are allowed; see the positional-string guard in the parser.
_CLEAN_SIG_RE = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)\(([^<>\\]*)\)$')
_PARAM_RE     = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)\s*(?::\s*([A-Za-z_][A-Za-z0-9_\[\]| ]*))?\s*(?:=\s*\S+)?')
_DEFAULT_MISSING = object()


def _parse_python_default_literal(raw_default: str) -> Any:
    default_text = str(raw_default or "").strip()
    if not default_text:
        return _DEFAULT_MISSING
    if default_text.lower() in {"none", "null"}:
        return None
    try:
        return ast.literal_eval(default_text)
    except (ValueError, SyntaxError):
        return _DEFAULT_MISSING


def _python_type_to_json_schema(ptype: str) -> dict:
    """Return a JSON Schema fragment for a Python type annotation string."""
    ptype_stripped = ptype.strip()
    if "|" in ptype_stripped:
        non_none = [part.strip() for part in ptype_stripped.split("|") if part.strip().lower() not in {"none", "null"}]
        if len(non_none) == 1:
            return _python_type_to_json_schema(non_none[0])
        if non_none:
            return {"anyOf": [_python_type_to_json_schema(part) for part in non_none]}
    list_match = re.match(r'^list\[([^\]]+)\]$', ptype_stripped, re.IGNORECASE)
    if list_match:
        return {"type": "array", "items": _python_type_to_json_schema(list_match.group(1))}
    dict_match = re.match(r'^dict(?:\[[^\]]*\])?$', ptype_stripped, re.IGNORECASE)
    if dict_match or ptype_stripped.lower() in ("dict", "object"):
        return {"type": "object"}
    ptype_lower = ptype_stripped.lower()
    if ptype_lower in ("bool", "boolean"):
        return {"type": "boolean"}
    if ptype_lower in ("int",):
        return {"type": "integer"}
    if ptype_lower in ("float", "number"):
        return {"type": "number"}
    return {"type": "string"}


def _parse_tool_signature(sig: str) -> tuple[str, list[dict]] | None:
    """Parse 'func_name(p1: type1, p2: type2)' into (name, params_list).

    Returns None when the signature looks like an example call (contains <>, backslashes,
    or has a quoted string as the first positional argument).
    """
    sig = sig.strip()
    # Reject example calls whose first argument is a string literal: func("...", ...)
    if re.match(r'^[A-Za-z_][A-Za-z0-9_]*\s*\(\s*["\']', sig):
        return None
    m = _CLEAN_SIG_RE.match(sig)
    if not m:
        return None
    func_name  = m.group(1)
    params_str = m.group(2).strip()

    params: list[dict] = []
    if params_str:
        for part in params_str.split(","):
            part = part.strip()
            if not part:
                continue
            pm = _PARAM_RE.match(part)
            if not pm:
                continue
            pname       = pm.group(1).strip()
            ptype       = (pm.group(2) or "str").strip()
            has_default = "=" in part
            default_raw = part.split("=", 1)[1].strip() if has_default else ""
            default_val = _parse_python_default_literal(default_raw) if has_default else _DEFAULT_MISSING
            param_info  = {"name": pname, "type": ptype, "required": not has_default}
            if default_val is not _DEFAULT_MISSING and default_val is not None:
                param_info["default"] = default_val
            params.append(param_info)

        # If params_str was non-empty but nothing parsed, the signature is a
        # placeholder like func(...) - treat it as an example and reject it so
        # a properly-typed overload later in the list can win the seen_names slot.
        if not params:
            return None

    return func_name, params


def build_tool_definitions(skills_payload: dict) -> list[dict]:
    """Convert the skills catalog payload into OpenAI-format JSON Schema tool definitions.

    Each clean function signature (e.g. 'get_datetime_data()' or 'set_task_prompt(name: str, ...)')
    becomes one tool entry. Example-call entries in the functions list are silently skipped.
    Compatible with Ollama's native tool schema.
    """
    obj_cache_key = id(skills_payload)
    cached_obj = _TOOL_DEFS_OBJ_CACHE.get(obj_cache_key)
    if cached_obj is not None:
        return cached_obj

    payload_key = json.dumps(skills_payload, sort_keys=True, ensure_ascii=False)
    cached = _TOOL_DEFS_CACHE.get(payload_key)
    if cached is not None:
        _TOOL_DEFS_OBJ_CACHE[obj_cache_key] = cached
        return cached

    tools:      list[dict] = []
    seen_names: set[str]   = set()

    for skill in skills_payload.get("skills", []):
        purpose         = skill.get("purpose", "")
        description     = purpose

        skill_module = None
        skill_module_path = str(skill.get("module", "")).strip()
        if skill_module_path:
            skill_module = _load_module_from_path(skill_module_path)

        skill_param_descriptions = skill.get("param_descriptions", {})

        for func_sig in skill.get("functions", []):
            parsed = _parse_tool_signature(func_sig)
            if parsed is None:
                continue
            func_name, params = parsed
            if func_name in seen_names:
                continue
            seen_names.add(func_name)

            # Prefer a per-function docstring over the skill-level description.
            func_description = description
            if skill_module:
                func_obj = getattr(skill_module, func_name, None)
                if func_obj and getattr(func_obj, "__doc__", None):
                    first_para = func_obj.__doc__.strip().split("\n\n")[0]
                    func_description = " ".join(first_para.split())

            properties: dict = {}
            required:   list = []
            func_param_descs = skill_param_descriptions.get(func_name, {})
            for p in params:
                param_name = p["name"]
                raw_desc   = func_param_descs.get(param_name, "").strip()
                param_desc = raw_desc if raw_desc else f"Parameter '{param_name}'."
                properties[param_name] = {
                    **_python_type_to_json_schema(p["type"]),
                    "description": param_desc,
                }
                if "default" in p:
                    properties[param_name]["default"] = p["default"]
                if p["required"]:
                    required.append(param_name)

            tool_func: dict = {
                "name":        func_name,
                "description": func_description,
                "parameters": {
                    "type":       "object",
                    "properties": properties,
                },
            }
            if required:
                tool_func["parameters"]["required"] = required

            tools.append({"type": "function", "function": tool_func})

    _TOOL_DEFS_CACHE.clear()
    _TOOL_DEFS_CACHE[payload_key] = tools
    _TOOL_DEFS_OBJ_CACHE.clear()
    _TOOL_DEFS_OBJ_CACHE[obj_cache_key] = tools
    return tools


# ----------------------------------------------------------------------------------------------------
def write_skills_catalog(payload: dict, output_path: Path) -> None:
    """Write a compact index and one inspectable catalog file per Skill."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    indexed_skills: list[dict[str, str]] = []
    for skill in payload.get("skills", []):
        relative_path = Path(str(skill.get("relative_path") or ""))
        skill_dir = output_path.parent / relative_path.parent.name
        skill_file = skill_dir / "skill_catalog.json"
        skill_dir.mkdir(parents=True, exist_ok=True)
        skill_file.write_text(json.dumps(skill, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        indexed_skills.append(
            {
                "skill_name":   str(skill.get("skill_name") or ""),
                "purpose":      str(skill.get("purpose") or "").strip().splitlines()[0][:240] if str(skill.get("purpose") or "").strip() else "",
                "functions":    list(skill.get("functions") or []),
                "catalog_file": skill_file.relative_to(output_path.parent).as_posix(),
            }
        )
    index = {key: value for key, value in payload.items() if key != "skills"}
    index["service"]               = "koreagent"
    index["service_label"]         = "KoreAgent"
    index["registration_mode"]     = "builtin"
    index["default_skill_name"]    = "system_skills"
    index["purpose"]               = "KoreAgent built-in tools."
    index["selection_description"] = "Built-in tools available to every conversation by default."
    index["skills"] = indexed_skills
    output_path.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


# ----------------------------------------------------------------------------------------------------
def main() -> None:
    args        = parse_catalog_args()
    skills_root = Path(args.skills_root).resolve()
    output_json_path = Path(args.output_json).resolve()

    skill_files = find_skill_files(skills_root=skills_root)
    if not skill_files:
        raise RuntimeError(f"No skill.md files found under {skills_root}")

    if not args.no_llm:
        ensure_ollama_running()

    payload = build_skills_payload(
        skills_root=skills_root,
        use_llm=not args.no_llm,
        model_name=args.model,
        num_ctx=args.num_ctx,
    )
    write_skills_catalog(payload, output_json_path)

    print(f"Wrote {to_workspace_relative_path(output_json_path)} with {len(payload['skills'])} skill summaries.")


# ----------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    main()
