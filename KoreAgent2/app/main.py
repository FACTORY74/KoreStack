"""Configure Agent2, build its catalogue and start the HTTP service."""
import argparse
import logging
import os
import sys
from pathlib import Path

import korellm_client
from agent_variant import LABEL
from api.startup import check_llm_dependency, run_api_mode
from api.state import update_startup_state
from KoreCommon.service_logging import configure_service_logging
from agent.orchestration.engine import OrchestratorConfig
from skills_catalog_builder import load_skills_payload
from skill_manager import skill_manager
from utils.runtime_logger import create_log_file_path
from utils.runtime_logger import SessionLogger
from utils.workspace_utils import get_agent_config_file
from utils.workspace_utils import get_controldata_dir
from utils.workspace_utils import get_logs_dir
from utils.workspace_utils import get_user_data_dir
from utils.workspace_utils import load_runtime_config


# ====================================================================================================
# MARK: CONSTANTS
# ====================================================================================================
DEFAULT_NUM_CTX      = 131072
MAX_ITERATIONS       = 25   # safety cap; model exits naturally via native tool calling
SKILLS_CATALOG_PATH  = Path(__file__).resolve().parent / "system_skills" / "skills_catalog.json"
LOG_DIR              = get_logs_dir()
DEFAULTS_FILE        = get_agent_config_file()

# Keys accepted from the runtime defaults file - must match the argparse dest names exactly.
_DEFAULTS_KEYS = {"ctx", "agentport"}

# All valid keys in the runtime defaults file - superset of _DEFAULTS_KEYS.
# Keys here that are not in _DEFAULTS_KEYS are read directly by skills or slash commands
# and are not passed through argparse.
_KNOWN_KEYS = _DEFAULTS_KEYS | {
    "temperature",
    "temperature_enabled",
    "seed",
    "seed_enabled",
    "korechaturl",
    "DataRootFolder",
    "ControlDataFolder",
    "UserDataFolder",
}


# ====================================================================================================
# MARK: DEFAULTS LOADING
# ====================================================================================================
def _load_defaults() -> dict:
    # Returns only recognised keys from the runtime defaults file.
    # Prints a startup warning listing any keys present in the file but not recognised.
    try:
        raw = load_runtime_config()
        if not isinstance(raw, dict):
            return {}
        accepted  = {k: v for k, v in raw.items() if k in _DEFAULTS_KEYS}
        unknown   = [k for k in raw if k not in _KNOWN_KEYS]
        if unknown:
            known_list = ", ".join(sorted(_KNOWN_KEYS))
            print(
                f"[defaults] Unrecognised key(s) ignored: {', '.join(sorted(unknown))}. "
                f"Recognised keys: {known_list}.",
                flush=True,
            )
        return accepted
    except Exception:
        return {}


# ====================================================================================================
# MARK: CLI
# ====================================================================================================
def parse_main_args() -> argparse.Namespace:
    # Priority: factory defaults < runtime defaults file < command-line args.
    file_defaults = _load_defaults()
    if os.environ.get("KOREAGENT2_PORT"):
        file_defaults["agentport"] = int(os.environ["KOREAGENT2_PORT"])

    parser = argparse.ArgumentParser(description="KoreAgent2 - web UI entrypoint.")
    parser.add_argument(
        "--ctx",
        type=int,
        default=DEFAULT_NUM_CTX,
        help="Context window for LLM calls.",
    )
    parser.add_argument(
        "--agentport",
        type=int,
        default=8000,
        metavar="PORT",
        help="Port for the web UI server (default 8000).",
    )
    parser.add_argument(
        "--agenthost",
        type=str,
        default=os.environ.get(f"{LABEL.upper()}_HOST") or "127.0.0.1",
        metavar="HOST",
        help="Interface address for the web UI (loopback by default).",
    )
    # Apply file defaults between factory defaults and CLI; set_defaults() is overridden
    # by any explicit CLI value but overrides argparse's own default= values.
    if file_defaults:
        parser.set_defaults(**file_defaults)
    return parser.parse_args()


# ====================================================================================================`r`n# MARK: MAIN ENTRYPOINT
# ====================================================================================================
def main() -> None:
    service_log_path = configure_service_logging(LABEL.lower(), "INFO")
    service_logger   = logging.getLogger(f"{LABEL.lower()}.service")
    service_logger.info("starting")
    try:
        args     = parse_main_args()
        log_path = create_log_file_path(log_dir=LOG_DIR)
        with SessionLogger(log_path) as logger:
            try:
                _run(args, logger, log_path)
            finally:
                service_logger.info("stopping log=%s", service_log_path)
    except Exception:
        service_logger.exception("startup failed")
        raise
    finally:
        service_logger.info("shutdown complete")


# ----------------------------------------------------------------------------------------------------
def _run(args, logger, log_path) -> None:
    # When running in batch mode Windows defaults stdout
    # to cp1252, which cannot encode the tick/cross characters printed in the
    # status block.  Reconfigure to UTF-8 early so all print() calls survive.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    korellm_client.register_llm_call_logger(logger.log_to_current_session)
    korellm_client.configure()
    runtime_config = load_runtime_config()
    korellm_client.configure_sampling_options(
        temperature         = runtime_config.get("temperature", 0.8),
        temperature_enabled = runtime_config.get("temperature_enabled", False),
        seed                = runtime_config.get("seed", 0),
        seed_enabled        = runtime_config.get("seed_enabled", False),
    )

    skills_payload = load_skills_payload(SKILLS_CATALOG_PATH)
    skill_manager.register_manifest(SKILLS_CATALOG_PATH)
    skill_manager.start_catalog_exporter()
    catalog_mtime  = SKILLS_CATALOG_PATH.stat().st_mtime if SKILLS_CATALOG_PATH.exists() else 0.0

    config = OrchestratorConfig(
        resolved_model      = "",
        system_one_model    = "",
        num_ctx             = args.ctx,
        max_predict         = 0,  # Populated by KoreLLM on sync.
        max_iterations      = MAX_ITERATIONS,
        skills_payload      = skills_payload,
        skills_catalog_path = SKILLS_CATALOG_PATH,
        catalog_mtime       = catalog_mtime,
    )

    korellm_client.register_session_config(config.resolved_model, args.ctx)

    _cd = get_controldata_dir()
    _ud = get_user_data_dir()
    _tick = chr(0x2713)
    _cross = chr(0x2717)

    logger.log_section("SYSTEM STATUS")
    logger.log(f"KoreLLM:   {korellm_client.get_active_host()} (pending)")
    print(f"Control data:    {_cd} {_tick if _cd.exists() else _cross}", flush=True)
    print(f"User data:       {_ud} {_tick if _ud.exists() else _cross}", flush=True)

    try:
        _raw_defaults  = load_runtime_config()
    except Exception:
        _raw_defaults  = {}
    _koreconv_url = str(_raw_defaults.get("korechaturl", "")).strip().rstrip("/")

    def _service_reachable(base_url: str) -> bool:
        if not str(base_url or "").strip():
            return False
        try:
            import urllib.request as _ur
            _ur.urlopen(f"{base_url}/status", timeout=3)
            return True
        except Exception:
            return False

    update_startup_state(
        service_status = "starting",
        message        = "Launching HTTP server",
        dependencies   = {
            "llm":      {"status": "pending", "detail": "KoreLLM health check pending"},
            "korechat": {"status": "pending", "detail": "KoreChat reachability pending"},
        },
    )

    def _background_startup() -> None:
        try:
            detail = check_llm_dependency(config)
        except Exception as exc:
            update_startup_state(dependencies={"llm": {"status": "degraded", "detail": str(exc)}})
            logger.log(f"KoreLLM:   {exc} {_cross}")
            print(f"Warning: {exc}  LLM calls will fail until the server is reachable.", flush=True)
        else:
            update_startup_state(dependencies={"llm": {"status": "ready", "detail": detail}})
            logger.log(f"KoreLLM:   {detail} {_tick}")

        _kc_ok = _service_reachable(_koreconv_url)
        logger.log(f"KoreChat:{_koreconv_url or '(not configured)'} {_tick if _kc_ok else _cross}")
        update_startup_state(
            service_status = "ready",
            message        = "Ready",
            dependencies   = {
                "korechat": {
                    "status": "ready" if _kc_ok else ("disabled" if not _koreconv_url else "degraded"),
                    "detail": _koreconv_url or "Not configured",
                }
            },
        )

    run_api_mode(
        config             = config,
        logger             = logger,
        log_path           = log_path,
        host               = args.agenthost,
        port               = args.agentport,
        background_startup = _background_startup,
    )


# ----------------------------------------------------------------------------------------------------
if __name__ == "__main__":
    main()
