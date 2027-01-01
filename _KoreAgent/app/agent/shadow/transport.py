"""Only network boundary for shadow mode. No skill executor or planner imports."""
import json
import time
from urllib.request import urlopen

from KoreCommon.suite_paths import get_suite_urls_map
from korellm_client import request


def local_counts():
    """Use only the gateway's cached numeric inventory, never database contents."""
    try:
        base = get_suite_urls_map().get("koredatagateway", "").rstrip("/")
        if base:
            with urlopen(base + "/api/coverage", timeout=1) as response:
                counts = json.load(response)["counts"]
            return {key: value for key, value in counts.items() if type(value) is int and value >= 0}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # Older gateway, offline service, or no usable inventory yet.
    return {}


def decide(state, questions, planner_id):
    # Short queue wait and lowest priority. KoreLLM's opportunistic flag only
    # accepts chat requests. An admitted decision can still occupy the GPU.
    payload = dict(source="KoreAgent", job=f"Shadow routing v2 planner {planner_id}",
                   priority=4, kind="decision", state=state, questions=questions,
                   queue_timeout=2, timeout=45)
    started = time.monotonic()
    result  = request("inference", "POST", payload, timeout=52)
    metrics = dict(decision_id=result.get("call_id"), model=result.get("model"),
                   decision_tokens=result.get("prompt_tokens"),
                   decision_seconds=round(time.monotonic() - started, 3))
    return result["answers"], metrics
