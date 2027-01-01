# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# FastAPI route group for version and model status endpoints.
#
# Registered into the FastAPI app by register_status_routes(), called from api/app.py.
#
# Endpoints:
#   GET /api/version    -- suite version string
#   GET /api/status     -- service and configured model status
#   GET /api/status/llm -- active runtime settings and resident models from KoreLLM
# MARK: FUNCTIONS
# Function inventory:
# - register_status_routes: Registers status routes for this module.
# - get_version: Returns version for this module.
# - get_service_status: Returns service status for this module.
# - get_llm_status: Returns model status including resident models.
# ====================================================================================================
from datetime import datetime
from agent_variant import LABEL


def register_status_routes(
    app,
    *,
    provider_status,
    get_active_num_ctx,
    get_active_max_predict,
    get_sampling_config,
    get_sandbox_enabled,
    get_web_skills_enabled,
    get_startup_state,
    get_version_text,
) -> None:
    def model_status(*, include_resident=False):
        return {
            **provider_status(include_resident=include_resident),
            "num_ctx":      get_active_num_ctx(),
            "max_predict":  get_active_max_predict(),
            "sampling":     get_sampling_config(),
            "sandbox":      get_sandbox_enabled(),
            "webskills":    get_web_skills_enabled(),
            "ts":           datetime.now().isoformat(timespec="seconds"),
        }

    @app.get("/api/version")
    @app.get("/version", include_in_schema=False)
    def get_version():
        return {"version": get_version_text()}

    @app.get("/api/status")
    @app.get("/status", include_in_schema=False)
    def get_service_status():
        startup      = get_startup_state() or {}
        dependencies = startup.get("dependencies") or {}
        service_status = startup.get("service_status") or "starting"
        message        = startup.get("message", "")
        return {
            "service":        LABEL,
            "status":         service_status,
            "message":        message,
            "started_at":     startup.get("started_at"),
            "dependencies":   dependencies,
            **model_status(),
        }

    @app.get("/api/status/llm")
    @app.get("/status/llm", include_in_schema=False)
    @app.get("/api/status/ollama", include_in_schema=False)
    @app.get("/status/ollama", include_in_schema=False)
    def get_llm_status():
        return model_status(include_resident=True)
