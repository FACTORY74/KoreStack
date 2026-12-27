# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# web tools state module. This file groups related implementation behind a focused module boundary;
# callers use its types and functions instead of duplicating its local policy or mechanics.
# MARK: FUNCTIONS
# Function inventory:
# - is_web_tool_name: Checks whether web tool name is true.
# - filter_tool_names: Filters tool names for this module.
# ====================================================================================================

from __future__ import annotations

import time
from functools import lru_cache

import httpx
from KoreCommon.suite_paths import get_suite_urls_map


SEARCH_TOOLS = frozenset({"search_web", "search_web_text"})
NAVIGATION_ONLY = (
    "General web search is unavailable. Use get_page_links on known sites and follow returned "
    "links with fetch_page_text instead of guessing URLs, or use local research."
)


@lru_cache(maxsize=2)
def _providers_available(url: str, interval: int) -> bool:
    """Read the service's effective settings, including environment overrides."""
    if not url:
        return False
    try:
        settings = httpx.get(url.rstrip("/") + "/api/settings/search-providers", timeout=0.7,
                             trust_env=False).raise_for_status().json()
        return bool(settings.get("ddg_enabled") or settings.get("ollama_enabled"))
    except (httpx.HTTPError, ValueError):
        return False


def unavailable_web_tools(enabled: bool) -> frozenset[str]:
    if not enabled:
        return WEB_TOOL_NAMES
    url = get_suite_urls_map().get("koreliveweb", "")
    return frozenset() if _providers_available(url, int(time.monotonic() // 15)) else SEARCH_TOOLS


WEB_TOOL_NAMES = frozenset(
    {
        "search_web",
        "search_web_text",
        "fetch_page_text",
        "get_page_links",
        "get_page_links_text",
        "lookup_wikipedia",
    }
)


def is_web_tool_name(tool_name: str) -> bool:
    return str(tool_name or "").strip() in WEB_TOOL_NAMES


def filter_tool_names(tool_names: set[str] | list[str] | tuple[str, ...], *, enabled: bool) -> set[str]:
    normalized = {str(name or "").strip() for name in tool_names if str(name or "").strip()}
    return normalized - unavailable_web_tools(enabled) if normalized & WEB_TOOL_NAMES else normalized
