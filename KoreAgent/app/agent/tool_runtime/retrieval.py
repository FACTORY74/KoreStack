"""Track bounded read attempts without interpreting the prompt."""
from urllib.parse import urlsplit

from web_tools_state import SEARCH_TOOLS as WEB_SEARCHES

SEARCHES = {"koredata_search", "koredata_search_recent", "koredata_research"}
PAGE_READS = {"fetch_page_text", "get_page_links", "get_page_links_text"}


def _page_host(name, arguments):
    if name in PAGE_READS:
        try:
            return urlsplit(str(arguments.get("url") or "")).hostname
        except ValueError:
            # Leave malformed URLs to the tool's normal validation.
            return None
    return None


class RetrievalAttempts:
    """Retire broken retrieval methods only for the current tool loop."""

    def __init__(self):
        self.blocked = set()
        self.failures = {}
        self.completed = {}
        self.rate_limited_hosts = set()

    def rate_limit_notice(self, name, arguments):
        host = _page_host(name, arguments)
        if host in self.rate_limited_hosts:
            return (f"HTTP 429: {host} is rate limited. No more page requests to this host this run. "
                    "Use another source or report the evidence gap.")
        return ""

    def record(self, name, key, output, round_num):
        if name in PAGE_READS:
            error = output.result.get("error") if isinstance(output.result, dict) else None
            message = error.get("message") if isinstance(error, dict) else error
            if message == "HTTP 429":
                host = _page_host(name, output.arguments)
                if host:
                    self.rate_limited_hosts.add(host)
            return
        if name not in SEARCHES | WEB_SEARCHES | {"working_data_rank", "working_data_fetch_full_text"}:
            return
        result = output.result
        failed = output.is_error or (isinstance(result, dict) and (
            result.get("error") or result.get("status") == "error")) or (isinstance(result, str) and result.startswith("Error:"))
        if failed:
            self.failures[name] = self.failures.get(name, 0) + 1
            if self.failures[name] >= 2:
                self.blocked.add(name)
        else:
            self.failures.pop(name, None)
            if name in SEARCHES | WEB_SEARCHES:
                self.completed[key] = round_num
