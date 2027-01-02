# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# KoreChat client helpers for KoreAgent2.
#
# KoreChat is a peer service managed by KoreStack (or started externally).
# This module provides the configured base URL and a reachability check.
#
# Configuration (runtime config / connections.korechat):
#   "korechaturl": "http://<suite-host>:<configured-korechat-port>"
#
# Related modules:
#   - input_layer/server.py                    -- uses get_base_url() for API endpoints
#   - input_layer/slash_command_handlers_sessions.py -- uses get_base_url() for session commands
#   - workspace_utils.py                       -- flattens connections.korechat -> korechaturl
# MARK: FUNCTIONS
# Function inventory:
# - _reachable: Implements the  reachable operation for this module.
# - is_reachable: Checks whether reachable is true.
# - get_base_url: Returns base url for this module.
# ====================================================================================================

import os
import urllib.request

from utils.workspace_utils import load_runtime_config


# ====================================================================================================
# MARK: STATE
# ====================================================================================================

_base_url: str | None = None  # cached on first call to get_base_url()


# ====================================================================================================
# MARK: HELPERS
# ====================================================================================================

# ----------------------------------------------------------------------------------------------------
def _reachable(url: str) -> bool:
    try:
        urllib.request.urlopen(f"{url}/status", timeout=3)
        return True
    except Exception:
        return False


# ====================================================================================================
# MARK: STATUS QUERY
# ====================================================================================================

# ----------------------------------------------------------------------------------------------------
def is_reachable() -> bool:
    """Return True if the configured KoreChat service responds at /status."""
    url = get_base_url()
    if not url:
        return False
    return _reachable(url)


# ----------------------------------------------------------------------------------------------------
def get_base_url() -> str | None:
    """Return the configured KoreChat base URL, reading config on first call."""
    global _base_url
    # Disposable test workers may maintain a local cwd but never bind a real conversation.
    if os.environ.get("KOREAGENT2_OFFLINE") == "1":
        return None
    if _base_url is None:
        try:
            raw = load_runtime_config()
            url = str(raw.get("korechaturl", "")).strip().rstrip("/")
            if url:
                _base_url = url
        except Exception:
            pass
    return _base_url
