"""Persistent task pages and controls."""
from fastapi import HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from persistent_tasks import TaskRequest
from task_execution import agent_step as agent_step


class Control(BaseModel):
    note: str = Field(default="", max_length=2000)
    objective: str | None = Field(default=None, min_length=1, max_length=5000)
    criteria: str | None = Field(default=None, min_length=1, max_length=2000)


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
        return store.create(request)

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
            return store.control(
                key,
                action,
                control.note.strip(),
                control.objective.strip() if control.objective is not None else None,
                control.criteria.strip() if control.criteria is not None else None,
            )
        except KeyError:
            raise HTTPException(404, "Task not found")
        except ValueError as exc:
            raise HTTPException(409, str(exc))

