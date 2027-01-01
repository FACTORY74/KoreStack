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
