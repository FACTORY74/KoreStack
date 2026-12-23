"""Persistent task pages and controls."""
from fastapi import HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from persistent_tasks import TaskRequest
from task_execution import agent_step as agent_step
from task_sources import network_choices
import task_workspace


class Control(BaseModel):
    note: str = Field(default="", max_length=2000)
    objective: str | None = Field(default=None, min_length=1, max_length=5000)
    criteria: str | None = Field(default=None, min_length=1, max_length=2000)
    minutes: int = Field(default=0, ge=0, le=10080)
    max_cycles: int = Field(default=0, ge=0, le=500)
    max_total_tokens: int = Field(default=0, ge=0, le=100_000_000)


def register_task_routes(app, store, web_dir, queue=None):
    @app.get("/tasks", include_in_schema=False)
    @app.get("/tasks/{key}", include_in_schema=False)
    def task_page(key: str = ""):
        return FileResponse(web_dir / "tasks.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/tasks")
    def tasks(summary: bool = False):
        return store.listing(summary=summary)

    @app.post("/api/tasks", status_code=201)
    def create_task(request: TaskRequest):
        try:
            return store.create(request)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/task-networks")
    def networks():
        try:
            return network_choices()
        except (OSError, ValueError, KeyError) as exc:
            raise HTTPException(503, f"Cannot load KoreAgentNetwork: {exc}") from exc

    @app.get("/api/tasks/{key}/workspace")
    def workspace(key: str, after: int = 0, query: str = "", state: str = "", kind: str = ""):
        try:
            with store.connect() as db:
                task = store.load(db, key)
                if task.get("mode") != "workspace":
                    raise KeyError(key)
                return task_workspace.inspect(db, task, after, query[:200], state, kind=kind)
        except KeyError as exc:
            raise HTTPException(404, "Workspace not found") from exc

    @app.post("/api/tasks/{key}/workspace/{item}/retry")
    def retry(key: str, item: int):
        try:
            return store.retry_item(key, item)
        except KeyError as exc:
            raise HTTPException(404, "Workspace not found") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/tasks/{key}/output")
    def task_output(key: str, path: str):
        try:
            return Response(store.preview(key, path), media_type="text/plain", headers={
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cache-Control": "no-store",
            })
        except KeyError as exc:
            raise HTTPException(404, "Task output not found") from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/tasks/{key}")
    def task_detail(key: str, after: int = 0):
        try:
            task = store.detail(key, after=after)
            return task if task is not None else Response(status_code=204)
        except KeyError:
            raise HTTPException(404, "Task not found")

    @app.delete("/api/tasks/{key}")
    def delete_task(key: str):
        try:
            store.delete(key, queue)
            return {"deleted": True}
        except KeyError:
            raise HTTPException(404, "Task not found")
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @app.post("/api/tasks/{key}/{action}")
    def command(key: str, action: str, control: Control):
        try:
            if action == "refresh-sources":
                return store.refresh_sources(key)
            return store.control(
                key,
                action,
                control.note.strip(),
                control.objective.strip() if control.objective is not None else None,
                control.criteria.strip() if control.criteria is not None else None,
                extension=control.model_dump(include={"minutes", "max_cycles", "max_total_tokens"}, exclude_defaults=True),
            )
        except KeyError:
            raise HTTPException(404, "Task not found")
        except (OSError, ValueError) as exc:
            raise HTTPException(409, str(exc))

