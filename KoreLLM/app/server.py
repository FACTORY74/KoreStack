import asyncio
import json
import sqlite3
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from KoreCommon.service_app import register_suite_shell_routes
from KoreCommon.suite_paths import get_suite_datacontrol_dir, get_suite_urls_map

from . import providers
from .activity import Activity, WINDOWS
from .config import Settings, load_settings
from .scheduler import Rejected, Scheduler


UI = Path(__file__).resolve().parents[2] / "KoreUI"
STATIC = UI / "KoreLLM" / "static"


class ResearchRun(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    mode: Literal["research", "lookup"]
    success: bool
    tools: int = Field(ge=1)
    tokens: int = Field(ge=0)
    searches: int = Field(ge=1)
    failed: int = Field(ge=0)
    empty: int = Field(ge=0)
    sources: int = Field(ge=0)
    questions: int = Field(ge=0)
    covered: int = Field(ge=0)
    seconds: float = Field(ge=0)


class Inference(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    source: str = Field(default="API", min_length=1, max_length=80)
    job: str = Field(default="", max_length=200)
    priority: int = Field(default=2, ge=1, le=4)
    opportunistic: bool = False
    kind: Literal["chat", "decision", "generate"] = "chat"
    model: str = Field(default="", max_length=512)
    messages: list[dict] = Field(default_factory=list)
    tools: list[dict] | None = None
    prompt: str = ""
    state: str | dict | list | None = None
    questions: dict | None = None
    images: list[str] | None = None
    options: dict = Field(default_factory=dict)
    format: dict | str | None = None
    keep_alive: int | str | None = None
    timeout: float | None = Field(default=None, gt=0, le=1800)
    queue_timeout: float = Field(default=900, gt=0, le=3600)
    stream: bool = False
    include_log: bool = False

    @model_validator(mode="after")
    def validate_input(self):
        if self.opportunistic and (self.priority != 4 or self.kind != "chat"):
            raise ValueError("Spare capacity is reserved for priority 4 chat calls.")
        if self.kind == "decision" and (self.state is None or not self.questions):
            raise ValueError("Decision requests require state and questions.")
        if self.kind == "generate" and not self.prompt:
            raise ValueError("A prompt is required.")
        if self.kind == "chat" and not self.messages:
            raise ValueError("Chat messages are required.")
        if self.stream and self.kind != "chat":
            raise ValueError("Only chat requests support streaming.")
        return self


class Pause(BaseModel):
    paused: bool


class ModelAction(BaseModel):
    model: str = Field(min_length=1, max_length=512)
    options: dict = Field(default_factory=dict)


def create_app(state_dir=None):
    @asynccontextmanager
    async def lifespan(app):
        root = state_dir or get_suite_datacontrol_dir() / "korellm"
        settings, app.state.options = load_settings(root)
        app.state.settings_file = root / "settings.json"
        app.state.scheduler = Scheduler(Activity(root / "activity.sqlite3"), settings, providers.infer)
        sampler = asyncio.create_task(app.state.scheduler.sample_capacity())
        try:
            yield
        finally:
            sampler.cancel()
            with suppress(asyncio.CancelledError):
                await sampler

    app = FastAPI(title="KoreLLM", lifespan=lifespan)
    register_suite_shell_routes(app, service_key="korellm", service_label="KoreLLM",
                                ui_elements_assets_dir=UI / "UIElements" / "assets")
    origins = {urlsplit(url)._replace(path="", query="", fragment="").geturl()
               for url in get_suite_urls_map().values()}
    app.add_middleware(CORSMiddleware, allow_origins=list(origins), allow_methods=["GET"])
    app.mount("/static", StaticFiles(directory=STATIC, check_dir=False), name="korellm-static")

    @app.get("/", include_in_schema=False)
    @app.get("/ui", include_in_schema=False)
    def page():
        return FileResponse(STATIC / "korellm" / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/status")
    async def status():
        scheduler = app.state.scheduler
        return dict(service="KoreLLM", ok=True, available=True, provider=scheduler.settings.provider,
                    active=len(scheduler.active), queued=len(scheduler.waiting), paused=scheduler.paused,
                    managing=scheduler.managing)

    @app.get("/api/config")
    async def config(effective: bool = False):
        settings = app.state.scheduler.saved
        if effective and settings.provider != "ollama":
            return settings.model_copy(update={"decision_model": ""})
        return settings

    @app.patch("/api/config")
    async def configure(changes: dict):
        scheduler = app.state.scheduler
        if scheduler.managing or (changes.keys() != {"chat_model"} and (scheduler.waiting or scheduler.active)):
            raise HTTPException(409, "Wait until the queue and provider are idle before changing settings.")
        try:
            settings = Settings.model_validate({**scheduler.saved.model_dump(), **changes})
            if "chat_model" in changes and not settings.chat_model:
                raise HTTPException(422, "Select a chat model.")
            settings.save(app.state.settings_file)
        except ValidationError as exc:
            raise HTTPException(422, exc.errors()[0]["msg"]) from exc
        scheduler.saved = settings
        scheduler.dispatch()
        return settings

    @app.get("/api/models/resident")
    def resident_models():
        # The dashboard polls this independently of activity. Avoid fetching
        # every installed model or tying queue visibility to provider health.
        settings = app.state.scheduler.settings.model_dump()
        if settings["provider"] != "ollama":
            return {"resident": None}
        try:
            return {"resident": providers.resident_models(settings)}
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.get("/api/models")
    def models():
        settings = app.state.scheduler.settings.model_dump()
        try:
            return dict(models=providers.list_models(settings),
                        resident=providers.resident_models(settings) if settings["provider"] == "ollama" else [])
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.post("/api/models/{action}")
    async def manage(action: Literal["preload", "unload"], body: ModelAction):
        scheduler = app.state.scheduler
        if scheduler.managing or scheduler.waiting or scheduler.active:
            raise HTTPException(409, "Provider is busy.")
        scheduler.managing = True
        try:
            settings = scheduler.settings.model_dump()
            if action == "preload":
                await asyncio.to_thread(providers.preload, settings, body.model, {**app.state.options, **body.options})
            else:
                await asyncio.to_thread(providers.unload, settings, body.model)
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(502, str(exc)) from exc
        finally:
            scheduler.managing = False
            scheduler.dispatch()
        return {"ok": True}

    @app.post("/api/queue/pause")
    async def pause(body: Pause):
        scheduler = app.state.scheduler
        scheduler.paused = body.paused
        scheduler.dispatch()
        return body

    @app.delete("/api/queue/{key}")
    async def cancel(key: int):
        if not app.state.scheduler.cancel(key):
            raise HTTPException(409, "Only waiting requests can be cancelled.")
        return {"ok": True}

    @app.get("/api/activity")
    def snapshot(seconds: int = 3600):
        if seconds not in WINDOWS:
            raise HTTPException(422, "Unsupported activity range.")
        scheduler = app.state.scheduler
        settings = scheduler.settings
        data = scheduler.history.snapshot(seconds)
        chat = scheduler.saved.chat_model
        for row in data["queue"]:
            if row["kind"] != "decision":
                row["model"] = chat
        now = time.time()
        data["queue"].sort(key=lambda row: (max(1, row["priority"] - int((now - row["queued"]) / 120)), row["id"]))
        return dict(**data, capacity=scheduler.forecast, provider=settings.provider, paused=scheduler.paused, concurrency=settings.concurrency,
                    models={"chat": settings.chat_model, "decision": settings.decision_model,
                            "pending_chat": chat if chat != settings.chat_model else None})

    @app.post("/api/calls/{key}/research")
    def research_metrics(key: int, run: ResearchRun):
        if not app.state.scheduler.history.record_research(key, run.model_dump()):
            raise HTTPException(404, "Unknown or unfinished call.")
        return {"ok": True}

    @app.get("/api/calls/{key}")
    def call_detail(key: int):
        detail = app.state.scheduler.history.detail(key)
        if detail is None:
            raise HTTPException(404, "No detailed log available for this call.")
        return JSONResponse(detail, headers={"Cache-Control": "no-store"})

    @app.post("/api/inference")
    async def inference(body: Inference, request: Request):
        scheduler = app.state.scheduler
        payload = body.model_dump(exclude_none=True, exclude={"include_log"})
        if body.kind == "decision":
            payload["timeout"] = body.timeout or 300
        else:
            settings = scheduler.settings
            payload["timeout"] = min(body.timeout or settings.generation_timeout, settings.generation_timeout)
            options = {**app.state.options, **body.options}
            limits = [settings.max_output_tokens]
            if body.opportunistic:
                payload["timeout"] = min(payload["timeout"], 90)
                limits.append(1536)
            for key in ("num_predict", "max_tokens"):
                if key in options:
                    limit = options.pop(key)
                    if type(limit) is not int or limit < 1:
                        raise HTTPException(422, f"{key} must be a positive integer.")
                    limits.append(limit)
            options["num_predict"] = min(limits)
            payload["options"] = options
        stream = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def emit(token):
            loop.call_soon_threadsafe(stream.put_nowait, token)

        try:
            ticket = scheduler.submit(payload, emit if body.stream else None)
        except Rejected as exc:
            raise HTTPException(exc.code, str(exc)) from exc
        except sqlite3.Error as exc:
            raise HTTPException(503, "Inference queue storage unavailable.") from exc

        async def diagnostics():
            fields = {"call_id": ticket.key}
            if body.include_log:
                try:
                    detail = await asyncio.to_thread(scheduler.history.detail, ticket.key)
                except sqlite3.Error:
                    detail = None
                fields["call_log"] = (detail["log"] if detail and detail["status"] not in ("running", "waiting")
                                      else f"KoreLLM call #{ticket.key}: log unavailable")
            return fields

        async def events():
            ticket.future.add_done_callback(lambda _: stream.put_nowait(None))
            try:
                while (token := await stream.get()) is not None:
                    yield json.dumps({"token": token}) + "\n"
                yield json.dumps({"result": {**ticket.future.result(), **await diagnostics()}}) + "\n"
            except Rejected as exc:
                yield json.dumps({"error": str(exc), **await diagnostics()}) + "\n"
            finally:
                scheduler.detach(ticket)

        if body.stream:
            return StreamingResponse(events(), media_type="application/x-ndjson")
        try:
            while not ticket.future.done():
                await asyncio.wait([ticket.future], timeout=1)
                if not ticket.future.done() and await request.is_disconnected():
                    raise HTTPException(499, "Client disconnected.")
            return {**ticket.future.result(), **await diagnostics()}
        except Rejected as exc:
            if body.include_log:
                return JSONResponse({"detail": str(exc), "error": {"code": "inference_failed", "message": str(exc)},
                                     **await diagnostics()}, status_code=exc.code)
            raise HTTPException(exc.code, str(exc)) from exc
        finally:
            scheduler.detach(ticket)

    return app


app = create_app()
