"""Single-turn model access. KoreLLM owns provider selection and inference."""
import json
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, model_validator

from KoreCommon.service_app import register_suite_shell_routes
from KoreCommon.suite_paths import get_suite_urls_map


UI     = Path(__file__).resolve().parents[1] / "KoreUI"
STATIC = UI / "KoreDirect"
app    = FastAPI(title="KoreDirect")
register_suite_shell_routes(app, service_key="koredirect", service_label="KoreDirect",
                            ui_elements_assets_dir=UI / "UIElements" / "assets")
app.mount("/static", StaticFiles(directory=STATIC), name="direct-static")


class Prompt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["chat", "decision"]
    text: str
    questions: dict[str, dict] | None = None

    @model_validator(mode="after")
    def validate_input(self):
        if not self.text.strip():
            raise ValueError("Enter text to run.")
        if self.kind == "chat" and self.questions is not None:
            raise ValueError("Questions apply only to the decision model.")
        if self.kind == "decision" and not self.questions:
            raise ValueError("Provide at least one decision question.")
        return self

    def payload(self):
        data = dict(source="KoreDirect", job="Prompt test", priority=2, kind=self.kind)
        if self.kind == "chat":
            data.update(messages=[{"role": "user", "content": self.text}], stream=True)
        else:
            data.update(state=self.text, questions=self.questions)
        return data


def hub_url(path: str) -> str:
    base = get_suite_urls_map().get("korellm")
    if not base:
        raise HTTPException(503, "KoreLLM is disabled or missing from the suite configuration.")
    return urljoin(base, path)


@app.get("/", include_in_schema=False)
@app.get("/ui", include_in_schema=False)
def page():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/models")
async def models():
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            response = await client.get(hub_url("/api/config?effective=true"))
            response.raise_for_status()
            settings = response.json()
            return {"chat": settings["chat_model"], "decision": settings.get("decision_model") or ""}
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise HTTPException(503, "Cannot read model settings. Check KoreLLM.") from exc


@app.post("/api/run")
async def run(prompt: Prompt):
    url = hub_url("/api/inference")

    async def events():
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(2700, connect=5)) as client:
                async with client.stream("POST", url, json=prompt.payload()) as response:
                    if response.is_error:
                        await response.aread()
                        detail = response.json().get("detail") or f"KoreLLM returned HTTP {response.status_code}"
                        yield json.dumps({"error": str(detail)}) + "\n"
                    elif prompt.kind == "decision":
                        await response.aread()
                        yield json.dumps({"result": response.json()}) + "\n"
                    else:
                        async for chunk in response.aiter_bytes():
                            yield chunk
        except (httpx.HTTPError, ValueError) as exc:
            yield json.dumps({"error": f"KoreLLM request failed. {exc}"}) + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})
