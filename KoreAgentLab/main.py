from pathlib import Path
import sys

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from KoreCommon.suite_paths import load_suite_config  # noqa: E402
from KoreCommon.stack_watchdog import start_from_environment  # noqa: E402


if __name__ == "__main__":
    suite = load_suite_config()
    service = suite["services"]["koreagentlab"]
    start_from_environment()
    uvicorn.run("KoreAgentLab.server:app", host=service.get("host") or suite["network"]["host"],
                port=service["port"])
