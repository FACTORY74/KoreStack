import json
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from KoreCommon.suite_paths import get_suite_config_file


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    provider: Literal["ollama", "openai"] = "ollama"
    base_url: str
    chat_model: str = Field(max_length=512)
    decision_model: str = Field(default="", max_length=512)
    concurrency: int = Field(default=1, ge=1, le=4)
    max_output_tokens: int = Field(default=131072, ge=1, le=131072, strict=True)
    generation_timeout: int = Field(default=900, ge=1, le=900, strict=True)

    @field_validator("base_url")
    @classmethod
    def local_server(cls, value):
        url = urlsplit(value)
        if (url.scheme not in ("http", "https") or url.hostname not in ("localhost", "127.0.0.1", "::1")
                or url.username is not None or url.password is not None or url.query or url.fragment
                or url.path.rstrip("/") not in ("", "/v1") or url.port == 0 or "\\" in value):
            raise ValueError("Use a loopback model server URL without credentials or query parameters.")
        return value.rstrip("/")

    def save(self, path: Path):
        temp = path.with_suffix(".tmp")
        temp.write_text(self.model_dump_json(indent=2), encoding="utf-8")
        temp.replace(path)


def load_settings(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    path = root / "settings.json"
    legacy = get_suite_config_file().with_name("koreagent_config.json")
    defaults = json.loads(legacy.read_text(encoding="utf-8-sig")) if legacy.exists() else {}
    if path.exists():
        settings = Settings.model_validate_json(path.read_bytes())
    else:
        settings = Settings(base_url=defaults.get("llmhost", "http://localhost:11434"),
                            chat_model=defaults.get("model", ""), decision_model=defaults.get("system_one_model", ""))
        settings.save(path)
    options = {"num_ctx": defaults.get("ctx", 8192)}
    for name in ("seed", "temperature"):
        if defaults.get(name + "_enabled"):
            options[name] = defaults[name]
    return settings, options
