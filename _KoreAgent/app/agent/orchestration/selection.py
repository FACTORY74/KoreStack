"""Turn-local schema selection and diagnostics for the normal planner.

Never infer intent from prompt text here. The planner names functions. The
catalogue controls availability and the executor continues to enforce gates.
Shadow scores are measured independently and never enter this module.
"""
from contextvars import ContextVar
from contextlib import contextmanager

from agent.tool_runtime.recovery import ToolRequestNormalizationError


# The full provider exchange remains available in KoreLLM by call ID. Avoid
# duplicating the growing request, response schema and history in every round.
compact_log = ContextVar("compact_agent_log", default=False)


@contextmanager
def concise_calls():
    token = compact_log.set(True)
    try:
        yield
    finally:
        compact_log.reset(token)


def capability_groups(catalog):
    """Give the interpreter compact signatures. Only execution needs full schemas."""
    groups = {}
    for entry in catalog:
        group = entry.get("skill_name") or entry.get("origin") or "tools"
        tools = groups.setdefault(group, {})
        desc  = entry.get("selection_description") or entry.get("description") or ""
        params = ", ".join(entry.get("param_names") or [])
        tools[entry["name"]] = f"({params}) {desc[:150]}" if params else desc[:150]
    return groups


_DISCOVERY = {"tools_catalog_list", "tools_active_add", "skills_search", "select_skills", "skills_list"}
_READERS   = {"working_data_get", "working_data_fetch_full_text", "working_data_list"}
_SEARCHES  = {"koredata_research", "koredata_search", "koredata_search_recent", "koredata_savedsearch_run"}


def signature(function):
    schema   = function.get("parameters") or {}
    required = schema.get("required") or []
    params   = []
    for key, spec in (schema.get("properties") or {}).items():
        kind = spec.get("type", "value") if isinstance(spec, dict) else "value"
        if kind == "array" and "maxItems" in spec:
            kind = f"array[{spec['maxItems']} max]"
        params.append(f"{key}{'' if key in required else '?'}: {kind}")
    purpose = (function.get("description") or "").splitlines()
    return f"{function['name']}({', '.join(params)})  {purpose[0][:180] if purpose else ''}"


class ToolSelection:
    """Project the active schemas without changing permissions or session state.

    Retain explicitly activated service tools, required companions, discovery
    and planned system operations. A discovery request or failed review
    restores the full active set for recovery, still subject to runtime gates.
    """
    def __init__(self, planned, system, log):
        self.planned = set(planned)
        self.system  = set(system)
        self.log     = log
        self.initial = 0
        self.last    = None
        self.seen    = set()
        self.expand  = False

    def check_offered(self, name):
        """A stale tool call must see its current schema before execution."""
        if self.last is not None and name in self.system and name not in self.last:
            self.expand = True
            raise ToolRequestNormalizationError(
                f"{name} was not offered this round. No action was taken. "
                "Check the next round's available schemas before retrying.")

    def for_round(self, definitions, outputs, review_count, number):
        available = {item["function"]["name"] for item in definitions or []}
        keep = set(available)
        if (self.planned & available and "tools_catalog_list" in available and not review_count and not self.expand
                and not any(item.function in _DISCOVERY for item in outputs)):
            keep -= self.system
            keep |= self.planned | {"tools_catalog_list", "tools_active_add", "get_datetime_data"}
            if self.planned & _SEARCHES:
                keep |= _READERS
        chosen = [item for item in definitions or [] if item["function"]["name"] in keep]
        names  = tuple(item["function"]["name"] for item in chosen)
        if number == 1:
            self.initial = len(names)
        if names != self.last:
            self.log(f"[tools] round {number} | offered {len(names)}/{len(available)} active | "
                     + (", ".join(names) or "no tools"))
            self.last = names
        for item in chosen:
            fn = item["function"]
            if fn["name"] not in self.seen:
                self.log("[tool schema] " + signature(fn))
                self.seen.add(fn["name"])
        return chosen


def check_array_limits(name, args, definitions):
    """Reject oversized arrays with actionable feedback before any HTTP side effect.

    Do not truncate inputs or split writes. The model decides how to revise a
    request, using the actual schema advertised for this round.
    """
    for item in definitions or []:
        fn = item["function"]
        if fn["name"] != name:
            continue
        props = (fn.get("parameters") or {}).get("properties", {})
        for key, value in args.items():
            spec = props.get(key)
            if not isinstance(value, list) or not isinstance(spec, dict):
                continue
            limit = spec.get("maxItems")
            if isinstance(limit, int) and len(value) > limit:
                raise ToolRequestNormalizationError(
                    f"{name}.{key} accepts at most {limit} items, received {len(value)}. "
                    "No action was taken. Revise the arguments before retrying.")
        return
