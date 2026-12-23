# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Session logger that writes timestamped run output to both stdout and a persistent log file.
#
# SessionLogger is used by main.py to record every stage of an orchestration run - tool call rounds,
# tool execution outputs, the final LLM response, and token metrics - so that runs can be reviewed
# after the fact without re-executing. Each session writes to a unique file named with the run timestamp.
#
# Related modules:
#   - main.py  -- creates a SessionLogger instance and logs all orchestration stages through it
# MARK: FUNCTIONS
# Primary types: SessionLogger.
# Function inventory:
# - __init__: Implements the   init   operation for this module.
# - close: Implements the close operation for this module.
# - __enter__: Implements the   enter   operation for this module.
# - __exit__: Implements the   exit   operation for this module.
# - log: Implements the log operation for this module.
# - log_section: Implements the log section operation for this module.
# - log_file_only: Implements the log file only operation for this module.
# - log_section_file_only: Implements the log section file only operation for this module.
# - create_log_file_path: Creates log file path for this module.
# ====================================================================================================


# ====================================================================================================
# MARK: IMPORTS
# ====================================================================================================
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
import sys


# ====================================================================================================
# MARK: CONSTANTS
# ====================================================================================================
SECTION_SEPARATOR = "=" * 100
_active_logger = ContextVar("agent_session_logger", default=None)


# ====================================================================================================
# MARK: LOGGER
# ====================================================================================================
class SessionLogger:
    def __init__(self, file_path: Path):
        self.file_path = file_path
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self._handle   = self.file_path.open("a", encoding="utf-8")

    # ----------------------------------------------------------------------------------------------------
    def close(self) -> None:
        self._handle.close()

    def __enter__(self) -> "SessionLogger":
        self._token = _active_logger.set(self)
        return self

    def __exit__(self, *_) -> None:
        _active_logger.reset(self._token)
        self.close()

    def log_to_current_session(self, message: str) -> None:
        """Use the current run's file, falling back to the service file outside a run."""
        (_active_logger.get() or self).log_file_only(message)

    # ----------------------------------------------------------------------------------------------------
    def log(self, message: str = "") -> None:
        text = str(message)

        try:
            print(text)
        except UnicodeEncodeError:
            output_encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
            safe_text = text.encode(output_encoding, errors="replace").decode(output_encoding, errors="replace")
            print(safe_text)

        self._handle.write(text + "\n")
        self._handle.flush()

    # ----------------------------------------------------------------------------------------------------
    def log_section(self, title: str) -> None:
        stamped = f"{title}  [{datetime.now().strftime('%H:%M:%S')}]"
        self.log("")
        self.log(SECTION_SEPARATOR)
        self.log(stamped)
        self.log(SECTION_SEPARATOR)
        self.log("")

    # ----------------------------------------------------------------------------------------------------
    def log_file_only(self, message: str = "") -> None:
        """Write to the log file only - no stdout. Used for verbose orchestration detail in chat mode."""
        text = str(message)
        self._handle.write(text + "\n")
        self._handle.flush()

    # ----------------------------------------------------------------------------------------------------
    def log_section_file_only(self, title: str) -> None:
        """Write a section header to the log file only - no stdout."""
        stamped = f"{title}  [{datetime.now().strftime('%H:%M:%S')}]"
        self.log_file_only("")
        self.log_file_only(SECTION_SEPARATOR)
        self.log_file_only(stamped)
        self.log_file_only(SECTION_SEPARATOR)
        self.log_file_only("")


# ====================================================================================================
# MARK: HELPERS
# ====================================================================================================
def create_log_file_path(log_dir: Path) -> Path:
    # Organise logs into YYYY-MM-DD dated subfolders to keep the logs root manageable.
    now      = datetime.now()
    date_dir = log_dir / now.strftime("%Y-%m-%d")
    return date_dir / f"run_{now.strftime('%Y%m%d_%H%M%S')}.txt"
