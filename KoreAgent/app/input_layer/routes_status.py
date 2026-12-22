# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# FastAPI route group for version and model status endpoints.
#
# Registered into the FastAPI app by register_status_routes(), called from server.py.
#
# Endpoints:
#   GET /version       -- return the suite version string
#   GET /status/ollama -- active runtime settings and 'ollama ps' row list
#
# Related modules:
#   - input_layer/server.py  -- registers this route group
#   - llm_client.py          -- get_ollama_ps_rows, get_active_host/model/num_ctx
# MARK: FUNCTIONS
# Function inventory:
# - register_status_routes: Registers status routes for this module.
# - get_version: Returns version for this module.
# - get_service_status: Returns service status for this module.
# - get_ollama_status: Returns ollama status for this module.
# ====================================================================================================
from datetime import datetime
import llm_hub


def register_status_routes(
    app,
    *,
    get_active_host,
    get_active_model,
    get_active_system_one_model,
    get_active_num_ctx,
    get_active_max_predict,
    get_ollama_sampling_config,
    get_ollama_offload_mode,
    is_llm_running,
    get_sandbox_enabled,
    get_web_skills_enabled,
    get_ollama_ps_rows,
    get_startup_state,
    get_version_text,
) -> None:
    def model_status(*, include_resident=False):
        if llm_hub.enabled():
            return llm_hub.provider_status(include_resident=include_resident)
        status = {
            "host": get_active_host(),
            "backend": "ollama",
            "model": get_active_model(),
            "system_one_model": get_active_system_one_model(),
            "llm_running": is_llm_running(),
        }
        if include_resident:
            try:
                status["rows"] = get_ollama_ps_rows()
            except Exception:
                status["rows"] = []
        return status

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
            "service":        "KoreAgent",
            "status":         service_status,
            "message":        message,
            "started_at":     startup.get("started_at"),
            "dependencies":   dependencies,
            **model_status(),
            "num_ctx":        get_active_num_ctx(),
            "max_predict":    get_active_max_predict(),
            "sampling":       get_ollama_sampling_config(),
            "offload_mode":   get_ollama_offload_mode(),
            "sandbox":        get_sandbox_enabled(),
            "webskills":      get_web_skills_enabled(),
            "ts":             datetime.now().isoformat(timespec="seconds"),
        }

    @app.get("/api/status/ollama")
    @app.get("/status/ollama", include_in_schema=False)
    def get_ollama_status():
        return {
            **model_status(include_resident=True),
            "num_ctx":      get_active_num_ctx(),
            "max_predict":  get_active_max_predict(),
            "sampling":     get_ollama_sampling_config(),
            "offload_mode": get_ollama_offload_mode(),
            "sandbox":      get_sandbox_enabled(),
            "webskills":    get_web_skills_enabled(),
            "ts":           datetime.now().isoformat(timespec="seconds"),
        }
