"""KoreAgentLab runs bounded, explicitly triggered batches, never production tools."""
import logging
import secrets
import sqlite3
from typing import Literal
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator

from KoreCommon.service_app import register_suite_shell_routes
from KoreCommon.suite_paths import get_suite_datacontrol_dir
from .evaluation import evaluate, prepare
from .execution import PROMPTS
from .store import Store

UI     = Path(__file__).resolve().parents[1] / "KoreUI"
STATIC = UI / "KoreAgentLab"
log    = logging.getLogger(__name__)


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    count: int = Field(default=5, ge=1, le=50)
    seed:  int = Field(default_factory=lambda: secrets.randbits(31), ge=0, le=2**31 - 1)
    probe: bool = True
    suite: Literal["execution", "news"] = "execution"
    target: str | None = None

    @model_validator(mode="after")
    def validate_suite(self):
        # Keep existing count/seed/probe-only news clients working.
        if "suite" not in self.model_fields_set and self.model_fields_set & {"count", "seed", "probe"}:
            self.suite = "news"
        if self.target is not None and (self.suite != "execution" or self.target not in PROMPTS):
            raise ValueError("Unknown execution test")
        if self.suite == "execution":
            self.count = 1 if self.target else len(PROMPTS)
            self.probe = True
        return self


def run(store, batch, options):
    try:
        with httpx.Client(trust_env=False) as client:
            catalogue, web, cases = prepare(client, options.count, options.seed, options.suite, options.target)
            store.snapshot(batch, catalogue, web)
            used = set()
            for index, case in enumerate(cases):
                if store.stopping(batch):
                    store.finish(batch, "cancelled")
                    return

                def save(index=index, case=case):
                    store.save(batch, index, case)

                try:
                    evaluate(client, catalogue, case, options.probe, save, used)
                except (ValueError, KeyError, TypeError, AttributeError) as exc:
                    case.update(status="error", reason=str(exc)[:300])
                except httpx.HTTPError as exc:
                    case.update(status="error", reason=str(exc)[:300])
                    save()
                    raise  # Do not flood an unavailable or paused hub.
                save()
            store.finish(batch, "cancelled" if store.stopping(batch) else "complete")
    except Exception as exc:
        log.exception("Lab batch %s stopped", batch)
        store.finish(batch, "failed", str(exc)[:300])


def create_app(root=None):
    store = Store((root or get_suite_datacontrol_dir() / "koreagentlab") / "lab.sqlite3")

    @asynccontextmanager
    async def lifespan(app):
        store.initialise()
        yield

    app = FastAPI(title="KoreAgentLab", lifespan=lifespan)
    register_suite_shell_routes(app, service_key="koreagentlab", service_label="KoreAgentLab",
                                ui_elements_assets_dir=UI / "UIElements/assets")
    app.mount("/static", StaticFiles(directory=STATIC), name="lab-static")

    @app.get("/", include_in_schema=False)
    def page():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/tests")
    def tests():
        return PROMPTS

    @app.post("/api/batches", status_code=202)
    def start(options: Batch, tasks: BackgroundTasks):
        try:
            batch = store.start(options.seed, options.count, options.probe, options.suite)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "Another batch is active.") from exc
        tasks.add_task(run, store, batch, options)
        return dict(id=batch, seed=options.seed)

    @app.post("/api/batches/{batch}/stop")
    def stop(batch: int):
        store.stop(batch)
        return dict(id=batch)

    @app.get("/api/report")
    def report(batch: int | None = None):
        try:
            return store.report(batch)
        except KeyError as exc:
            raise HTTPException(404, "Unknown batch.") from exc

    return app


app = create_app()
