# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# ToolCallResult dataclass: the value returned by skill_executor.execute_tool_call().
#
# Bundles tool name, function, module path, arguments, result, status, and error message
# into one object with dict-compatible .get() / __getitem__ access so callers can treat
# results as either an object or a dict.  .display_name() produces a readable log label.
#
# Related modules:
#   - skill_executor.py  -- constructs ToolCallResult on every skill invocation
#   - tool_loop.py       -- consumes ToolCallResult to build LLM tool-result messages
# MARK: FUNCTIONS
# Primary types: ToolCallResult.
# Function inventory:
# - is_error: Checks whether error is true.
# - get: Returns this module's primary operation.
# - __getitem__: Implements the   getitem   operation for this module.
# - to_dict: Implements the to dict operation for this module.
# - display_name: Implements the display name operation for this module.
# ====================================================================================================
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class ToolCallResult:
    tool: str
    function: str
    module: str
    arguments: dict[str, Any]
    result: Any
    status: str = "ok"
    error: str = ""

    @property
    def is_error(self) -> bool:
        return self.status != "ok"

    def failure_details(self) -> dict:
        payload = self.result
        if isinstance(payload, str) and payload.lstrip().startswith("{"):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {}
        if not isinstance(payload, dict):
            payload = {}
        error = payload.get("error")
        detail = error if isinstance(error, dict) else payload
        category = str(detail.get("code") or "tool_error")
        retryable = detail.get("retryable", category in {"network_error", "timeout", "unavailable"}) is True
        return {"category": category, "retryable": retryable,
                "guidance": "Check current state before retrying." if retryable else "Correct the request or choose another approach."}

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "function": self.function,
            "module": self.module,
            "arguments": self.arguments,
            "result": self.result,
            "status": self.status,
            "error": self.error,
            "is_error": self.is_error,
            **(self.failure_details() if self.is_error else {}),
        }

    def display_name(self) -> str:
        module = Path(self.module).stem
        return f"{self.tool} -> {module}.{self.function}()" if self.tool else f"{module}.{self.function}()"
