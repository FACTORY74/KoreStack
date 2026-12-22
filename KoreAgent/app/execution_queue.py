# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Shared prompt-execution queue for KoreAgent.
#
# Provides:
#   task_queue   -- module-level TaskQueue that serialises stateful agent turns.
#                  Enqueue a callable with task_queue.enqueue(name, kind, fn); the worker
#                  thread executes items one at a time. KoreLLM schedules inference.
#                  Tasks with a name already queued or active are silently deduplicated.
#
# Queue state is persisted to datacontrol/koreagent/task_queue.json on every enqueue/dequeue so the
# web UI and other tooling can observe pending and active tasks.
#
# Scheduled prompt definitions and their execution belong to KoreCron.
# MARK: FUNCTIONS
# Primary types: TaskQueue.
# Function inventory:
# - _safe_metadata: Implements the  safe metadata operation for this module.
# - __init__: Implements the   init   operation for this module.
# - run_lock: Runs lock for this module.
# - enqueue: Implements the enqueue operation for this module.
# - get_state: Returns state for this module.
# - clear_pending: Clears pending for this module.
# - stop: Stops this module's primary operation.
# - _delete_state: Implements the  delete state operation for this module.
# - _write_state: Implements the  write state operation for this module.
# - _worker_loop: Implements the  worker loop operation for this module.
# - _run_item: Implements the  run item operation for this module.
# - _request_cancel: Implements the  request cancel operation for this module.
# ====================================================================================================


# ====================================================================================================
# MARK: IMPORTS
# ====================================================================================================
import json
import os
import threading
import time
from collections import deque
from llm_hub import job_origin, origin
from datetime import datetime
from pathlib import Path


_DEFAULT_TIMEOUT_BY_KIND: dict[str, int] = {
    "api_chat": 15 * 60,
    "koreconv": 15 * 60,
}
_TIMEOUT_POLL_SECS = 0.5
_STALL_GRACE_SECS = 30
_STATE_FILE_LOCK = threading.Lock()


def _safe_metadata(metadata: dict | None) -> dict:
    """Return a detached JSON-safe metadata mapping for queue observability."""
    if not isinstance(metadata, dict):
        return {}
    try:
        value = json.loads(json.dumps(metadata))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


# ====================================================================================================
# MARK: TASK QUEUE
# ====================================================================================================
# task_queue serialises agent jobs. Stateless work packets bypass this queue.
#
# Enqueue a task with task_queue.enqueue(name, kind, fn) -- returns False if a task with the
# same name is already queued or running (deduplication).  The queue worker executes items
# sequentially on its own daemon thread, holding run_lock for the duration of each item.
#
class TaskQueue:
    """Sequential LLM-call queue with deduplication and state-file visibility.

    One item executes at a time.  Enqueueing a name that is already queued or active
    is a no-op (returns False) to prevent backlog from repeated schedule triggers.
    """

    def __init__(self, state_path: Path | None = None) -> None:
        self._run_lock   = threading.Lock()    # held while a task executes
        self._state_lock = threading.Lock()    # protects _deque / _queued_names / _active
        self._has_work   = threading.Event()
        self._shutdown   = threading.Event()
        self._deque:         deque      = deque()
        self._queued_names:  set[str]   = set()
        self._active:        dict | None = None
        self._last_terminal: dict | None = None
        self._state_path = state_path
        self._worker         = threading.Thread(
            target = self._worker_loop,
            daemon = True,
            name   = "task-queue-worker",
        )
        self._worker.start()
        self._write_state()

    # ----------------------------------------------------------------------------------------------------
    @property
    def run_lock(self) -> threading.Lock:
        """The raw serialisation lock for coordinated queue access."""
        return self._run_lock

    # ----------------------------------------------------------------------------------------------------
    def enqueue(
        self,
        name: str,
        kind: str,
        fn,
        label: str = "",
        timeout_seconds: int | None = None,
        cancel_fn=None,
        metadata: dict | None = None,
    ) -> bool:
        """Append *fn* to the execution queue.

        Returns False without enqueueing if *name* already appears in the queue or is
        currently active (deduplication guard for repeated schedule triggers).
        """
        with self._state_lock:
            if name in self._queued_names or (self._active and self._active["name"] == name):
                return False
            self._deque.append({
                "name":      name,
                "kind":      kind,
                "label":     label,
                "queued_at": datetime.now().isoformat(timespec="seconds"),
                "queued_ts": time.time(),
                "fn":        fn,
                "timeout_seconds": timeout_seconds,
                "cancel_fn": cancel_fn,
                "metadata": _safe_metadata(metadata),
            })
            self._queued_names.add(name)
        self._has_work.set()
        self._write_state()
        return True

    # ----------------------------------------------------------------------------------------------------
    def get_state(self, pending_limit: int | None = None) -> dict:
        """Return a JSON-serialisable snapshot of current queue state."""
        now_ts = time.time()
        with self._state_lock:
            active        = dict(self._active) if self._active else None
            last_terminal = dict(self._last_terminal) if self._last_terminal else None
            pending_count = len(self._deque)   # authoritative count before any preview truncation
            queue_count   = pending_count + (1 if active else 0)
            pending_items = list(self._deque)
            if pending_limit is not None:
                visible_pending_limit = max(0, pending_limit - (1 if active else 0))
                pending_items = pending_items[:visible_pending_limit]
            pending = [
                {
                    "name": item["name"],
                    "kind": item["kind"],
                    "label": item.get("label", ""),
                    "queued_at": item["queued_at"],
                    "timeout_seconds": item.get("timeout_seconds"),
                    "metadata":        _safe_metadata(item.get("metadata")),
                }
                for item in pending_items
            ]
            next_prompts: list[dict] = []
            if active:
                next_prompts.append({
                    "name":       active["name"],
                    "kind":       active["kind"],
                    "label":      active.get("label", ""),
                    "started_at": active.get("started_at"),
                    "timeout_seconds": active.get("timeout_seconds"),
                    "cancel_requested": bool(active.get("cancel_requested", False)),
                    "cancel_reason": active.get("cancel_reason"),
                    "timed_out": bool(active.get("timed_out", False)),
                    "metadata": _safe_metadata(active.get("metadata")),
                    "state":      "active",
                })
            next_prompts.extend([
                {
                    "name":      item["name"],
                    "kind":      item["kind"],
                    "label":     item.get("label", ""),
                    "queued_at": item["queued_at"],
                    "timeout_seconds": item.get("timeout_seconds"),
                    "metadata":        _safe_metadata(item.get("metadata")),
                    "state":     "pending",
                }
                for item in pending_items
            ])

            active_age_s = None
            active_timeout_s = None
            active_timeout_exceeded = False
            active_cancel_requested = False
            if active:
                started_ts = active.get("started_ts")
                timeout_s = active.get("timeout_seconds")
                if isinstance(started_ts, (int, float)):
                    active_age_s = max(0.0, now_ts - float(started_ts))
                if isinstance(timeout_s, (int, float)) and timeout_s > 0:
                    active_timeout_s = int(timeout_s)
                    if active_age_s is not None and active_age_s >= float(timeout_s):
                        active_timeout_exceeded = True
                active_cancel_requested = bool(active.get("cancel_requested", False))

            pending_ages = [
                max(0.0, now_ts - float(item.get("queued_ts")))
                for item in self._deque
                if isinstance(item.get("queued_ts"), (int, float))
            ]
            oldest_pending_age_s = max(pending_ages) if pending_ages else None
            queue_lag_s = active_age_s if active_age_s is not None else oldest_pending_age_s
            stalled = bool(
                active
                and (
                    (active_timeout_exceeded and (active_age_s or 0.0) >= (float(active_timeout_s or 0) + _STALL_GRACE_SECS))
                    or (active_cancel_requested and (active_age_s or 0.0) >= _STALL_GRACE_SECS)
                )
            )

        return {
            "active":                active,
            "pending":               pending,
            "pending_count":         pending_count,
            "queue_count":           queue_count,
            "queued_prompt_count":   queue_count,
            "next_prompts":          next_prompts,
            "next_prompts_limit":    pending_limit,
            "pending_preview_limit": pending_limit,
            "active_age_s":          int(active_age_s) if active_age_s is not None else None,
            "active_timeout_s":      active_timeout_s,
            "active_timeout_exceeded": active_timeout_exceeded,
            "active_cancel_requested": active_cancel_requested,
            "oldest_pending_age_s":  int(oldest_pending_age_s) if oldest_pending_age_s is not None else None,
            "queue_lag_s":           int(queue_lag_s) if queue_lag_s is not None else None,
            "stalled":               stalled,
            "last_terminal":         last_terminal,
            "updated_at":            datetime.now().isoformat(timespec="seconds"),
        }

    # ----------------------------------------------------------------------------------------------------
    def clear_pending(self) -> list[str]:
        """Remove all not-yet-started items from the queue.

        Returns the names of every cancelled item so callers can close their associated
        event queues.  The currently active item is not affected.
        """
        with self._state_lock:
            cancelled = [item["name"] for item in self._deque]
            self._deque.clear()
            self._queued_names.clear()
        self._write_state()
        return cancelled

    # ----------------------------------------------------------------------------------------------------
  
    def stop(self) -> None:
        """Request worker shutdown without waiting for non-cooperative task threads."""
        self._shutdown.set()
        self._has_work.set()
        self._worker.join(timeout=1.0)
        self._delete_state()

    # ----------------------------------------------------------------------------------------------------
  
    def _delete_state(self) -> None:
        try:
            path = self._get_state_path()
            with _STATE_FILE_LOCK:
                path.unlink(missing_ok=True)
        except Exception as exc:
            try:
                from llm_client import log_to_session
                log_to_session(f"[scheduler] Could not delete task queue state file: {exc}")
            except Exception:
                # State-file cleanup is observability only.  Never let a logging
                # failure turn queue shutdown into a secondary exception path.
                pass

    # ----------------------------------------------------------------------------------------------------
  
    def _write_state(self) -> None:
        try:
            path = self._get_state_path()
            state_text = json.dumps(self.get_state(), indent=2)
            with _STATE_FILE_LOCK:
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary_path = path.with_suffix(
                    f"{path.suffix}.{os.getpid()}.{id(self)}.{threading.get_ident()}.tmp"
                )
                with temporary_path.open("w", encoding="utf-8") as state_file:
                    state_file.write(state_text)
                    state_file.flush()
                    os.fsync(state_file.fileno())
                for attempt in range(3):
                    try:
                        os.replace(temporary_path, path)
                        break
                    except PermissionError:
                        if attempt == 2:
                            raise
                        time.sleep(0.05)
        except Exception as exc:
            try:
                from llm_client import log_to_session
                log_to_session(f"[scheduler] Could not write task queue state file: {exc}")
            except Exception:
                # Queue execution must continue even if the status mirror cannot be
                # written or logged; the in-memory queue is authoritative.
                pass

    def _get_state_path(self) -> Path:
        if self._state_path is not None:
            return self._state_path
        from utils.workspace_utils import get_controldata_dir
        return get_controldata_dir() / "koreagent" / "task_queue.json"

    # ----------------------------------------------------------------------------------------------------
  
    def _worker_loop(self) -> None:
        while not self._shutdown.is_set():
            self._has_work.wait(timeout=1.0)
            self._has_work.clear()

            while not self._shutdown.is_set():
                # Bail if nothing to do.
                with self._state_lock:
                    if not self._deque:
                        break

                # Coordinate with any external holder, then re-check for shutdown.
                with self._run_lock:
                    if self._shutdown.is_set():
                        return

                    # Dequeue under state lock; re-check in case the queue was cleared while waiting.
                    with self._state_lock:
                        if not self._deque:
                            break
                        item             = self._deque.popleft()
                        self._queued_names.discard(item["name"])
                        timeout_s = item.get("timeout_seconds")
                        if timeout_s is None:
                            timeout_s = _DEFAULT_TIMEOUT_BY_KIND.get(str(item.get("kind", "")))
                        now_ts = time.time()
                        self._active     = {
                            "name":       item["name"],
                            "kind":       item["kind"],
                            "label":      item.get("label", ""),
                            "started_at": datetime.now().isoformat(timespec="seconds"),
                            "started_ts": now_ts,
                            "timeout_seconds": timeout_s,
                            "cancel_requested": False,
                            "cancel_reason": None,
                            "cancel_requested_at": None,
                            "timed_out": False,
                            "metadata": _safe_metadata(item.get("metadata")),
                        }

                    self._write_state()
                    try:
                        # Reset per-task search session state so that DDG success flags from a
                        # previous task do not carry over and trigger spurious retry delays.
                        try:
                            from KoreLiveWeb.app.web_search import reset_search_session
                            reset_search_session()
                        except Exception:
                            # Search-session reset is a hygiene step between tasks, not
                            # part of task correctness, so failures stay non-fatal.
                            pass

                        cancellation_reason: str | None = None
                        task_done = threading.Event()
                        task_error: dict[str, Exception] = {}

                        def _run_item() -> None:
                            try:
                                with origin(*job_origin(item)):
                                    item["fn"]()
                            except Exception as exc:
                                task_error["exc"] = exc
                            finally:
                                task_done.set()

                        runner = threading.Thread(target=_run_item, daemon=True, name=f"task-runner-{item['name']}")
                        runner.start()

                        while not task_done.wait(_TIMEOUT_POLL_SECS):
                            active     = self._active or {}
                            timeout_s  = active.get("timeout_seconds")
                            started_ts = active.get("started_ts")
                            elapsed_s  = (time.time() - float(started_ts)) if isinstance(started_ts, (int, float)) else None

                            if self._shutdown.is_set() and cancellation_reason is None:
                                self._request_cancel(item, reason="shutdown")
                                cancellation_reason = "shutdown"
                                break

                            if (
                                cancellation_reason is None
                                and isinstance(timeout_s, (int, float))
                                and timeout_s > 0
                                and elapsed_s is not None
                                and elapsed_s >= float(timeout_s)
                            ):
                                self._request_cancel(item, reason="timeout")
                                cancellation_reason = "timeout"
                                break

                        if cancellation_reason == "timeout":
                            with self._state_lock:
                                self._last_terminal = {
                                    "name": item["name"],
                                    "kind": item["kind"],
                                    "state": "timed_out",
                                    "ended_at": datetime.now().isoformat(timespec="seconds"),
                                    "metadata": _safe_metadata(item.get("metadata")),
                                }
                            try:
                                from llm_client import log_to_session
                                log_to_session(
                                    f"[scheduler] Task '{item['name']}' timed out and was released from the queue. "
                                    "Its cancellation hook was invoked; any non-cooperative work may continue in the background."
                                )
                            except Exception:
                                pass
                        elif "exc" in task_error:
                            raise task_error["exc"]
                    except Exception:
                        # Log the failure so it is visible in the log file and
                        # the /logs/stream SSE endpoint.
                        try:
                            import traceback
                            from llm_client import log_to_session
                            log_to_session(
                                f"[scheduler] Task '{item['name']}' raised an exception:\n"
                                + traceback.format_exc()
                            )
                        except Exception:
                            # Avoid recursive failure if session logging itself is broken.
                            pass
                    with self._state_lock:
                        self._active = None
                    if not self._shutdown.is_set():
                        self._write_state()

    def _request_cancel(self, item: dict, reason: str) -> None:
        with self._state_lock:
            if self._active is not None:
                self._active["cancel_requested"] = True
                self._active["cancel_reason"] = reason
                self._active["cancel_requested_at"] = datetime.now().isoformat(timespec="seconds")
                if reason == "timeout":
                    self._active["timed_out"] = True
        self._write_state()

        cancel_fn = item.get("cancel_fn")
        if callable(cancel_fn):
            try:
                cancel_fn(reason)
                return
            except Exception:
                # Fall back to the generic orchestration stop path if the task-
                # specific cancellation hook is absent or fails.
                pass

        # Default cancellation path for orchestration-backed work.
        try:
            session_id = str(_safe_metadata(item.get("metadata")).get("session_id") or "").strip()
            if session_id:
                from agent.orchestration.engine import request_stop_for_session
                request_stop_for_session(session_id, reason)
            else:
                from agent.orchestration.engine import clear_stop
                from agent.orchestration.engine import request_stop
                request_stop(reason)
                clear_stop()
        except Exception:
            # Cancellation is best-effort here; callers observe timeout/shutdown state
            # via _active even if the downstream stop signal cannot be delivered.
            pass


# ====================================================================================================
# MARK: MODULE INSTANCES
# ====================================================================================================
# task_queue is the shared singleton used by server-side prompt execution.
task_queue: TaskQueue = TaskQueue()
