# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# KoreDocs configuration loader.
#
# Reads host and port from the suite-level config/korestack_config.json.
# Exposes a module-level cfg dict so server.py can import one name.
#
# Defaults:
#   port: from config/korestack_config.json
#   host: 127.0.0.1
#
# Related modules:
#   - app/server.py  -- imports cfg, load()
# MARK: FUNCTIONS
# Function inventory:
# - load: Loads this module's primary operation.
# ====================================================================================================
from __future__ import annotations

import sys
from pathlib import Path

_SUITE_ROOT = Path(__file__).resolve().parents[2]   # KoreStack/
if str(_SUITE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SUITE_ROOT))

from KoreCommon.suite_config import load_service_config

_DEFAULTS = {
    "port": None,
    "host": "127.0.0.1",
    "log_level": "info",
}


def load() -> dict:
    return load_service_config(
        service_key="koredocs",
        defaults=_DEFAULTS,
        suite_root=_SUITE_ROOT,
        env_overrides={
            "host": "KOREDOCS_HOST",
            "log_level": "KOREDOCS_LOG_LEVEL",
        },
        require_port=True,
    )


cfg = load()
