# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# FastAPI route group for log file listing and streaming endpoints.
#
# Registered into the FastAPI app by register_log_routes(), called from server.py.
#
# Endpoints:
#   GET /logs                    -- list all log directories and filenames
#   GET /logs/latest             -- path of the most recently written log file
#   GET /logs/{date}/{filename}  -- serve a specific log file as a line array
#   GET /logs/stream             -- SSE: fan-out tail of all log lines from push_log_line()
#   GET /logs/file?path=<path>   -- SSE: tail a specific log file with historic backfill
#
# Related modules:
#   - input_layer/server.py  -- registers this group; provides push_log_line and subscriber lists
# MARK: FUNCTIONS
# Function inventory:
# - register_log_routes: Registers log routes for this module.
# - list_logs: Lists logs for this module.
# - get_latest_log: Returns latest log for this module.
# - get_log_file: Returns log file for this module.
# - stream_logs: Implements the stream logs operation for this module.
# - _generate: Implements the  generate operation for this module.
# - stream_log_file: Implements the stream log file operation for this module.
# ====================================================================================================
import queue
import time
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import StreamingResponse


def register_log_routes(
    app,
    *,
    log_dir: Path,
    shutdown_event_getter,
    log_poll_secs: float,
    sse,
    set_latest_log_path,
    get_latest_log_file,
    get_log_backfill,
    log_subscribers,
    log_subscribers_lock,
) -> None:
    @app.get("/api/logs")
    @app.get("/logs", include_in_schema=False)
    def list_logs():
        result = []
        if log_dir.exists():
            for day_dir in sorted(log_dir.iterdir(), reverse=True):
                if day_dir.is_dir():
                    files = sorted([file_path.name for file_path in day_dir.glob("*.txt")], reverse=True)
                    result.append({"date": day_dir.name, "files": files})
        return {"log_dirs": result}

    @app.get("/api/logs/latest")
    @app.get("/logs/latest", include_in_schema=False)
    def get_latest_log():
        latest = get_latest_log_file()
        if latest is None:
            return {"path": None}
        set_latest_log_path(latest)
        return {"path": str(latest)}

    @app.get("/api/logs/{date}/{filename}")
    @app.get("/logs/{date}/{filename}", include_in_schema=False)
    def get_log_file(date: str, filename: str):
        if not all(char.isalnum() or char in "-_." for char in date + filename):
            raise HTTPException(status_code=400, detail="Invalid path characters")
        log_path = log_dir / date / filename
        if not log_path.exists() or not log_path.is_file():
            raise HTTPException(status_code=404, detail="Log file not found")
        try:
            log_path.resolve().relative_to(log_dir.resolve())
        except ValueError:
            raise HTTPException(status_code=400, detail="Path outside log directory")
        return {"lines": log_path.read_text(encoding="utf-8", errors="replace").splitlines()}

    @app.get("/api/logs/stream")
    @app.get("/logs/stream", include_in_schema=False)
    def stream_logs(snapshot: bool = False):
        backfill = get_log_backfill()

        def _generate():
            subscriber: queue.Queue = queue.Queue(maxsize=1000)
            with log_subscribers_lock:
                log_subscribers.append(subscriber)
            try:
                if snapshot:
                    yield sse({"type": "history", "path": backfill[-1].get("path") if backfill else None,
                               "lines": [item["text"] for item in backfill]})
                else:
                    for item in backfill:
                        yield sse(item)
                while True:
                    shutdown_event = shutdown_event_getter()
                    if shutdown_event.is_set():
                        break
                    try:
                        item = subscriber.get(timeout=log_poll_secs)
                        yield sse(item)
                    except queue.Empty:
                        yield ": keepalive\n\n"
            except GeneratorExit:
                pass
            finally:
                with log_subscribers_lock:
                    try:
                        log_subscribers.remove(subscriber)
                    except ValueError:
                        pass

        return StreamingResponse(_generate(), media_type="text/event-stream")

    @app.get("/api/logs/file")
    @app.get("/logs/file", include_in_schema=False)
    def stream_log_file(path: str, snapshot: bool = False):
        try:
            requested = Path(path).resolve()
            requested.relative_to(log_dir.resolve())
        except (ValueError, OSError):
            raise HTTPException(status_code=400, detail="Path outside log directory")
        if not requested.is_file():
            raise HTTPException(status_code=404, detail="Log file not found")

        def _generate():
            # Resume from the bytes actually read. Writes during snapshot delivery
            # must be picked up on the first live poll.
            try:
                with requested.open("rb") as handle:
                    lines  = handle.read().decode("utf-8", errors="replace").splitlines()
                    offset = handle.tell()
            except OSError:
                return
            if snapshot:
                yield sse({"type": "history", "lines": lines})
            else:
                for line in lines:
                    yield sse({"type": "log", "text": line, "ts": ""})
            del lines

            try:
                while True:
                    shutdown_event = shutdown_event_getter()
                    if shutdown_event.is_set():
                        break
                    try:
                        size = requested.stat().st_size
                        if size > offset:
                            with requested.open("rb") as handle:
                                handle.seek(offset)
                                new_bytes = handle.read()
                                offset    = handle.tell()
                            for line in new_bytes.decode("utf-8", errors="replace").splitlines():
                                if line:
                                    yield sse({"type": "log", "text": line, "ts": datetime.now().isoformat(timespec="seconds")})
                        else:
                            yield ": keepalive\n\n"
                    except OSError:
                        yield ": keepalive\n\n"
                    time.sleep(log_poll_secs)
            except GeneratorExit:
                pass

        return StreamingResponse(_generate(), media_type="text/event-stream")
