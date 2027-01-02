from __future__ import annotations

# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Entry point for KoreStack.
# Bootstraps the package application or utility from the command line.
# MARK: FUNCTIONS
# Primary types: ServiceSpec, StackManager.
# Function inventory:
# - _hidden_windows_creation_flags: Implements the  hidden windows creation flags operation for this module.
# - get_ui_assets_dir: Returns ui assets dir for this module.
# - _service_cfg: Implements the  service cfg operation for this module.
# - _require_service_port: Implements the  require service port operation for this module.
# - is_service_enabled: Checks whether service enabled is true.
# - _service_host: Implements the  service host operation for this module.
# - _merge_dict: Implements the  merge dict operation for this module.
# - load_suite_config: Loads suite config for this module.
# - resolve_root_path: Resolves root path for this module.
# - resolve_data_root: Resolves data root for this module.
# - get_stack_paths: Returns stack paths for this module.
# - _dc: Implements the  dc operation for this module.
# - _du: Implements the  du operation for this module.
# - build_child_env: Builds child env for this module.
# - build_services: Builds services for this module.
# - setup_logging: Implements the setup logging operation for this module.
# - parse_args: Parses args for this module.
# - resolve_services: Resolves services for this module.
# - probe_http: Implements the probe http operation for this module.
# - service_health_timeout: Implements the service health timeout operation for this module.
# - port_accepts_tcp: Implements the port accepts tcp operation for this module.
# - probe_http_with_retry: Implements the probe http with retry operation for this module.
# - __init__: Implements the   init   operation for this module.
# - get_service_spec: Returns service spec for this module.
# - invalidate_snapshot_cache: Implements the invalidate snapshot cache operation for this module.
# - get_live_processes: Returns live processes for this module.
# - start: Starts this module's primary operation.
# - start_service: Starts service for this module.
# - stop_service: Stops service for this module.
# - restart_service: Implements the restart service operation for this module.
# - _stop_process_tree: Implements the  stop process tree operation for this module.
# - stop: Stops this module's primary operation.
# - _watch_loop: Implements the  watch loop operation for this module.
# - _scan: Implements the  scan operation for this module.
# - _slug_for: Implements the  slug for operation for this module.
# - _refresh_loop: Implements the  refresh loop operation for this module.
# - snapshot: Implements the snapshot operation for this module.
# - _compute_snapshot: Implements the  compute snapshot operation for this module.
# - _probe_one: Implements the  probe one operation for this module.
# - print_snapshot: Implements the print snapshot operation for this module.
# - _get_stack_service_config: Implements the  get stack service config operation for this module.
# - _bootstrap_data_dirs: Implements the  bootstrap data dirs operation for this module.
# - main: Starts this module's primary operation.
# - _signal_handler: Implements the  signal handler operation for this module.
# ====================================================================================================

import argparse
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import IO

try:
    from .dashboard import serve_dashboard
    from .ollama_control import OllamaControl
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from dashboard import serve_dashboard
    from ollama_control import OllamaControl

log: logging.Logger = logging.getLogger("korestack")


def _hidden_windows_creation_flags() -> int:
    """Prevent console windows when the service manager starts child services."""
    if os.name != "nt":
        return 0
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


SUITE_ROOT = Path(__file__).resolve().parent.parent
STACK_ROOT = Path(__file__).resolve().parent
STACK_STATIC_DIR = Path(
    os.environ.get(
        "KORE_KORESTACK_STATIC_DIR",
        str(SUITE_ROOT / "KoreUI" / "KoreStack" / "static"),
    )
).resolve()
UI_ELEMENTS_ASSETS = SUITE_ROOT / "KoreUI" / "UIElements" / "assets"
SUITE_CONFIG_FILE = SUITE_ROOT / "config" / "korestack_config.json"


@dataclass(frozen=True)
class ServiceSpec:
    slug: str
    label: str
    cwd: Path
    script: str
    url: str
    health_url: str
    description: str


SERVICE_META: dict[str, dict[str, object]] = {
    "koreagentlab": {
        "label": "KoreAgentLab",
        "cwd": SUITE_ROOT / "KoreAgentLab",
        "script": "main.py",
        "url_suffix": "/",
        "health_suffix": "/health/ready",
        "description": "Test tool selection against news-driven prompts and review missed calls.",
    },
    "koredirect": {
        "label": "KoreDirect",
        "cwd": SUITE_ROOT / "KoreDirect",
        "script": "main.py",
        "url_suffix": "/ui",
        "health_suffix": "/health/ready",
        "description": "Test a single prompt against the language or decision model.",
    },
    "korellm": {
        "label": "KoreLLM",
        "cwd": SUITE_ROOT / "KoreLLM",
        "script": "main.py",
        "url_suffix": "/ui",
        "health_suffix": "/health/ready",
        "description": "Shared model inference, provider configuration and request activity.",
    },
    "koreagent2": {
        "label": "KoreAgent2",
        "cwd": SUITE_ROOT / "KoreAgent2",
        "script": "main.py",
        "url_suffix": "/",
        "health_suffix": "/health/ready",
        "port_env": "KOREAGENT2_PORT",
        "description": "Second-generation agent and conversation UI.",
    },
    "korechat": {
        "label": "KoreChat",
        "cwd": SUITE_ROOT / "KoreChat",
        "script": "main.py",
        "url_suffix": "/ui",
        "health_suffix": "/health/ready",
        "description": "Shared conversation-state service for agent and comms flows.",
    },
    "koredatagateway": {
        "label": "KoreData",
        "cwd": SUITE_ROOT / "KoreData",
        "script": "main.py",
        "url_suffix": "/",
        "health_suffix": "/health/ready",
        "description": "KoreData gateway with the feed, library, reference, and RAG services behind it.",
    },
    "koredocs": {
        "label": "KoreDocs",
        "cwd": SUITE_ROOT / "KoreDocs",
        "script": "main.py",
        "url_suffix": "/ui",
        "health_suffix": "/health/ready",
        "port_arg": "--port",
        "description": "KoreDocs file manager plus the doc, sheet, and diagram editors.",
    },
    "korecode": {
        "label": "KoreCode",
        "cwd": SUITE_ROOT / "KoreCode",
        "script": "main.py",
        "url_suffix": "/ui",
        "health_suffix": "/health/ready",
        "port_arg": "--port",
        "description": "KoreCode lightweight code editor rooted at the KoreStack workspace.",
    },
    "korecomms": {
        "label": "KoreComms",
        "cwd": SUITE_ROOT / "KoreComms",
        "script": "main.py",
        "url_suffix": "/",
        "health_suffix": "/health/ready",
        "description": "KoreComms UI and API for conversation and activity flows.",
    },
    "koreliveweb": {
        "label": "KoreLiveWeb",
        "cwd": SUITE_ROOT / "KoreLiveWeb",
        "script": "main.py",
        "url_suffix": "/",
        "health_suffix": "/health/ready",
        "port_arg": "--port",
        "description": "Standalone live web skill service for search, fetch, navigation, research, and Wikipedia lookup.",
    },
    "korecron": {
        "label": "KoreCron", "cwd": SUITE_ROOT / "KoreCron", "script": "main.py", "url_suffix": "/ui", "health_suffix": "/health/ready", "description": "Schedules that trigger system tests, unit tests, or a named KoreAgentNetwork network.",
    },
    "koretest2": {
        "label": "KoreTest2", "cwd": SUITE_ROOT / "KoreTest2", "script": "main.py", "url_suffix": "/ui", "health_suffix": "/health/ready", "description": "Incremental build-keyed prompt testing, results, and analysis logs.",
    },
    "koreunittest": {
        "label": "KoreUnitTest", "cwd": SUITE_ROOT / "KoreUnitTest", "script": "main.py", "url_suffix": "/ui", "health_suffix": "/health/ready", "description": "Build-keyed unit tests, one Python file per test, with results and output logs.",
    },
    "koreagentnetwork": {
        "label": "KoreAgentNetwork", "cwd": SUITE_ROOT / "KoreAgentNetwork", "script": "main.py", "url_suffix": "/ui", "health_suffix": "/health/ready", "description": "Visual processing networks with named data ports and bounded Python execution.",
    },
}

# URL compatibility aliases only. The UI owns artwork, keyed by service slug.
SERVICE_URL_ALIASES = {
    "koredatagateway": "koredata",
    "koretest2":       "koretest",
    "koreunittest":    "koretest",
}


def get_ui_assets_dir() -> Path:
    return UI_ELEMENTS_ASSETS


def _service_cfg(config: dict, slug: str) -> dict:
    services = config.get("services") if isinstance(config.get("services"), dict) else {}
    service_cfg = services.get(slug)
    return service_cfg if isinstance(service_cfg, dict) else {}


def _require_service_port(config: dict, slug: str) -> int:
    service_cfg = _service_cfg(config, slug)
    port = service_cfg.get("port")
    if port is None:
        raise RuntimeError(f"Missing services.{slug}.port in config/korestack_config.json")
    return int(port)


def is_service_enabled(config: dict, slug: str) -> bool:
    service_cfg = _service_cfg(config, slug)
    enabled = service_cfg.get("enabled")
    return slug != "koreagent" and (enabled is None or bool(enabled))


def _service_host(config: dict, slug: str) -> str:
    network = config.get("network") if isinstance(config.get("network"), dict) else {}
    network_host = str(network.get("host") or "127.0.0.1").strip()
    service_cfg = _service_cfg(config, slug)
    return str(service_cfg.get("host") or network_host).strip()


def _merge_dict(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_dict(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_suite_config() -> dict:
    if not SUITE_CONFIG_FILE.exists():
        return {}
    try:
        raw = json.loads(SUITE_CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("failed to parse suite config %s: %s", SUITE_CONFIG_FILE, exc)
        return {}
    return raw if isinstance(raw, dict) else {}


def resolve_root_path(value: object, default: str) -> Path:
    return (SUITE_ROOT / str(value or default)).resolve()


def resolve_data_root(config: dict) -> Path:
    paths = config.get("paths") if isinstance(config.get("paths"), dict) else {}
    return resolve_root_path(paths.get("dataroot"), ".")


def get_stack_paths(config: dict) -> dict[str, Path]:
    paths = config.get("paths") if isinstance(config.get("paths"), dict) else {}
    dataroot    = resolve_data_root(config)
    datacontrol = (dataroot / "datacontrol").resolve()
    datauser    = (dataroot / "datauser").resolve()

    def _dc(key: str, default: str) -> Path:
        return (datacontrol / str(paths.get(key) or default)).resolve()

    def _du(key: str, default: str) -> Path:
        return (datauser / str(paths.get(key) or default)).resolve()

    return {
        "path config":       SUITE_CONFIG_FILE,
        "dataroot":          dataroot,
        "datacontrol":       datacontrol,
        "datauser":          datauser,
        "conversation_data": _dc("korechat",  "korechat"),
        "comms_data":       _dc("korecomms", "korecomms"),
        "koredata_data":    _dc("koredata",  "koredata"),
        "koreagent_data":   _dc("koreagent", "koreagent"),
        "koreagent2_data":  _dc("koreagent2", "koreagent2"),
        "koredocs":         _dc("koredocs",  "koredocs"),
        "korecron":         _dc("korecron",  "korecron"),
        "koretest2":        _dc("koretest2", "koretest2"),
        "koreunittest":    _dc("koreunittest", "koreunittest"),
        "docs_data":        _du("docs_data", "KoreFiles"),
    }


def build_child_env(config: dict) -> dict[str, str]:
    env = dict(os.environ)
    stack_paths = get_stack_paths(config)
    network = config.get("network") if isinstance(config.get("network"), dict) else {}
    services = config.get("services") if isinstance(config.get("services"), dict) else {}
    connections = config.get("connections") if isinstance(config.get("connections"), dict) else {}

    env["PYTHONUTF8"] = "1"
    suite_python_path = str(SUITE_ROOT)
    existing_python_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(part for part in (suite_python_path, existing_python_path) if part)
    env["KORE_SUITE_ROOT"] = str(SUITE_ROOT)
    env["KORE_SUITE_CONFIG"] = str(SUITE_CONFIG_FILE)
    env["KORE_SUITE_DATAROOT"] = str(stack_paths["dataroot"])
    env["KORE_SUITE_DATACONTROL"] = str(stack_paths["datacontrol"])
    env["KORE_SUITE_DATAUSER"] = str(stack_paths["datauser"])
    env["KORE_UIELEMENTS_ASSETS_DIR"] = str(get_ui_assets_dir())


    if network.get("host"):
        env["KORECHAT_HOST"] = str(network["host"])
        env["KORECOMMS_HOST"] = str(network["host"])

    _network_host = str(network.get("host") or "127.0.0.1")
    env["KOREAGENT2_HOST"] = _service_host(config, "koreagent2")

    if connections.get("korechat"):
        env["KORECOMMS_KORECHAT_URL"] = str(connections["korechat"])
    else:
        _korechat_port = _require_service_port(config, "korechat")
        env["KORECOMMS_KORECHAT_URL"] = f"http://{_network_host}:{_korechat_port}"

    env["KORECHAT_DATA_DIR"] = str(stack_paths["conversation_data"])
    env["KORECOMMS_DATA_DIR"] = str(stack_paths["comms_data"])
    env["KOREDATA_DATA_DIR"] = str(stack_paths["koredata_data"])
    env["KOREAGENT_DATA_DIR"] = str(stack_paths["koreagent_data"])
    env["KOREAGENT2_DATA_DIR"] = str(stack_paths["koreagent2_data"])
    env["KOREDOCS_CONTROL_DIR"] = str(stack_paths["koredocs"])
    env["KOREDOCS_DATA_DIR"]    = str(stack_paths["datauser"])
    _korestack_cfg = services.get("korestack") if isinstance(services.get("korestack"), dict) else {}
    _korestack_port = int(_korestack_cfg.get("port")) if _korestack_cfg and _korestack_cfg.get("port") is not None else None
    if _korestack_port is None:
        raise RuntimeError("Missing services.korestack.port in config/korestack_config.json")
    _suite_urls: dict[str, str] = {"korestack": f"http://{_network_host}:{_korestack_port}/"}
    for _slug, _meta in SERVICE_META.items():
        if not is_service_enabled(config, _slug):
            continue
        _port = _require_service_port(config, _slug)
        _host = _service_host(config, _slug)
        _url  = f"http://{_host}:{_port}{_meta['url_suffix']}"
        _key  = SERVICE_URL_ALIASES.get(_slug)
        if _key and (_key == _slug or _key not in SERVICE_META):  # an alias must never overwrite another service
            _suite_urls[_key] = _url
        _suite_urls[_slug] = _url

    # KoreData child UIs inherit the shared shell directly, so they need concrete
    # child-service URLs rather than falling back to the current page origin.
    _koredata_children = {
        "korefeed":      "/",
        "korelibrary":   "/",
        "korereference": "/",
        "korerag":       "/",
        "korescrape":    "/",
        "koregraph":     "/",
        "koretex":       "/",
    }
    for _slug, _suffix in _koredata_children.items():
        if not is_service_enabled(config, _slug):
            continue
        _port = _require_service_port(config, _slug)
        _host = _service_host(config, _slug)
        _suite_urls[_slug] = f"http://{_host}:{_port}{_suffix}"

    env["KORE_SUITE_URLS"] = json.dumps(_suite_urls)

    return env


def build_services(config: dict) -> dict[str, ServiceSpec]:
    result: dict[str, ServiceSpec] = {}
    for slug, meta in SERVICE_META.items():
        if not is_service_enabled(config, slug):
            continue
        port = _require_service_port(config, slug)
        host = _service_host(config, slug)
        base_url = f"http://{host}:{port}"
        result[slug] = ServiceSpec(
            slug=slug,
            label=str(meta["label"]),
            cwd=Path(meta["cwd"]),
            script=str(meta["script"]),
            url=base_url + str(meta["url_suffix"]),
            health_url=base_url + str(meta["health_suffix"]),
            description=str(meta["description"]),
        )
    return result


def setup_logging(log_dir: Path) -> None:
    """Route all [korestack] messages to a rolling log file; keep console quiet."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log.setLevel(logging.DEBUG)
    handler = RotatingFileHandler(
        log_dir / "korestack.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=4,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-8s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
    log.addHandler(handler)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Launch and manage the Kore system through KoreStack.")
    parser.add_argument("command", nargs="?", choices=("start", "status"), default="start")
    parser.add_argument(
        "--services",
        default="all",
        help="Comma-separated service list. Valid values: all, " + ", ".join(SERVICE_META) + ".",
    )
    parser.add_argument("--host", default=None, help="KoreStack landing page bind address.")
    parser.add_argument("--ui-port", type=int, default=None, help="KoreStack landing page port.")
    parser.add_argument("--open-browser", action="store_true", help="Open the KoreStack landing page after startup.")
    parser.add_argument("--dry-run", action="store_true", help="Show what would start without launching child processes.")
    return parser.parse_args()


def resolve_services(raw: str, services: dict[str, ServiceSpec]) -> list[ServiceSpec]:
    selected = [part.strip().lower() for part in raw.split(",") if part.strip()]
    if not selected or selected == ["all"]:
        preferred_order = (
            "korechat",
            "korellm",
            "koredirect",
            "koreagent2",
            "koredatagateway",
            "koredocs",
            "korecode",
            "korecomms",
            "koreliveweb",
            "koretest2",
            "koreunittest",
            "koreagentlab",
            "korecron",
            "koreagentnetwork",
        )
        return [services[key] for key in preferred_order if key in services]

    unknown = [name for name in selected if name not in services]
    if unknown:
        valid = ", ".join(sorted(services))
        raise SystemExit(f"Unknown service selection: {', '.join(unknown)}. Valid values: {valid}, all")

    for dependency, consumers in (
        ("korechat", ("koreagent2",)),
        ("korellm", ("koreagent2", "koredirect", "koreagentlab")),
    ):
        if dependency in selected:
            first = min(selected.index(name) for name in (dependency, *consumers) if name in selected)
            selected.remove(dependency)
            selected.insert(first, dependency)
    return [services[name] for name in selected]


def _classify_readiness(payload: object, status_code: int) -> str:
    if not 200 <= status_code < 300:
        if isinstance(payload, dict) and str(payload.get("status") or "").lower() == "starting":
            return "starting"
        return "unready"
    if not isinstance(payload, dict):
        return "reachable"

    status = str(payload.get("status") or "").strip().lower()
    if status == "degraded":
        return "degraded"
    if status in {"starting", "pending"}:
        return "starting"
    if status in {"unready", "unavailable", "failed", "error"}:
        return "unready"
    if payload.get("ready") is False or payload.get("available") is False:
        return "unready"
    if (
        status in {"ready", "ok"}
        or payload.get("ready") is True
        or payload.get("available") is True
        or payload.get("ok") is True
    ):
        return "ready"
    return "reachable"


def probe_service_health(url: str, timeout: float = 1.5) -> tuple[bool, str, str]:
    """Return HTTP reachability, readiness state, and a concise probe detail."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            status_code = response.status
            body = response.read(65536)
    except urllib.error.HTTPError as exc:
        status_code = exc.code
        body = exc.read(65536)
    except Exception as exc:
        return False, "unreachable", exc.__class__.__name__

    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = None

    readiness = _classify_readiness(payload, status_code)
    detail = f"HTTP {status_code}"
    if isinstance(payload, dict) and payload.get("message"):
        detail += f": {payload['message']}"
    return True, readiness, detail


def probe_http(url: str, timeout: float = 1.5) -> tuple[bool, str]:
    reachable, _, detail = probe_service_health(url, timeout=timeout)
    return reachable, detail


def service_health_timeout(spec: ServiceSpec) -> float:
    """Return the probe budget appropriate to each service's request model."""
    # KoreChat holds long-lived event streams alongside its API. Allow enough
    # time for a status response to reach the event loop under normal load.
    return 12.0 if spec.slug == "korechat" else 1.5


def port_accepts_tcp(host: str, port: int, timeout: float = 0.25) -> bool:
    """Return True when *host:port* accepts TCP quickly enough to justify an HTTP probe."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0
    except OSError:
        return False
    finally:
        sock.close()


def probe_http_with_retry(url: str, attempts: int = 3, interval: float = 0.8) -> tuple[bool, str]:
    """Probe *url* up to *attempts* times, waiting *interval* seconds between tries."""
    detail = "not tried"
    for _ in range(attempts):
        reachable, detail = probe_http(url)
        if reachable:
            return True, detail
        time.sleep(interval)
    return False, detail


def changed_service_slugs(before, after, roots):
    """KoreCommon and KoreFile are shared by suite services. Include deleted and renamed paths."""
    changed = set()
    for path in before.keys() | after.keys():
        if before.get(path) == after.get(path):
            continue
        if path.is_relative_to(SUITE_ROOT / "KoreCommon") or path.is_relative_to(SUITE_ROOT / "KoreFile"):
            return set(roots.values())
        changed.update(slug for root, slug in roots.items() if path.is_relative_to(root))
    return changed


class StackManager:
    def __init__(self, services: list[ServiceSpec], child_env: dict[str, str], stack_paths: dict[str, Path], log_dir: Path) -> None:
        self._services = services
        self._service_map = {spec.slug: spec for spec in services}
        self._child_env = child_env
        self._stack_paths = stack_paths
        self._log_dir = log_dir
        self._processes: dict[str, subprocess.Popen[bytes]] = {}
        self._started_at: dict[str, float] = {}
        self._log_handles: dict[str, IO[bytes]] = {}
        self._lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._refresh_stop = threading.Event()
        self._snapshot_cache = self._initial_snapshot()
        self._refresh_thread = threading.Thread(target=self._refresh_loop, daemon=True)
        self._refresh_thread.start()
        self._watch_thread = threading.Thread(target=self._watch_loop, daemon=True)
        self._watch_thread.start()

    def get_service_spec(self, slug: str) -> ServiceSpec | None:
        return self._service_map.get(slug)

    def invalidate_snapshot_cache(self) -> None:
        # The refresh worker owns probe I/O. Keep the previous snapshot visible until
        # it publishes the next one instead of making an HTTP request wait on probes.
        return

    def get_live_processes(self) -> list[subprocess.Popen[bytes]]:
        with self._lock:
            return [proc for proc in self._processes.values() if proc.poll() is None]

    def start(self, stop_event: threading.Event | None = None) -> None:
        for spec in self._services:
            if stop_event is not None and stop_event.is_set():
                return
            self.start_service(spec.slug)

    def start_service(self, slug: str) -> bool:
        spec = self._service_map.get(slug)
        if spec is None:
            raise KeyError(slug)

        with self._lock:
            existing = self._processes.get(slug)
            if existing is not None and existing.poll() is None:
                return False

        parsed_url = urllib.parse.urlparse(spec.health_url)
        probe_host = parsed_url.hostname or ""
        probe_port = parsed_url.port
        if probe_host and probe_port and port_accepts_tcp(probe_host, probe_port):
            reachable, detail = probe_http(spec.health_url, timeout=service_health_timeout(spec))
            if reachable:
                log.info("reusing %s %s url=%s", spec.label, detail, spec.url)
                return False

        script_path = spec.cwd / spec.script
        if not script_path.exists():
            raise SystemExit(f"Missing service entrypoint: {script_path}")

        # Build the spawn command and env, injecting the current port fresh from the spec.
        spawn_port = parsed_url.port
        meta = SERVICE_META.get(slug, {})
        spawn_env = dict(self._child_env)
        spawn_env["KORESTACK_SERVICE_NAME"] = slug
        port_env_key = meta.get("port_env")
        if port_env_key:
            spawn_env[str(port_env_key)] = str(spawn_port)
        cmd = [sys.executable, spec.script]
        port_arg = meta.get("port_arg")
        if port_arg:
            cmd.extend([str(port_arg), str(spawn_port)])

        self._log_dir.mkdir(parents=True, exist_ok=True)
        log_path = self._log_dir / f"{slug}.log"
        log_fh: IO[bytes] = open(log_path, "ab")  # noqa: SIM115
        proc = subprocess.Popen(
            cmd,
            cwd=str(spec.cwd),
            env=spawn_env,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            creationflags=_hidden_windows_creation_flags(),
        )
        with self._lock:
            old_fh = self._log_handles.pop(slug, None)
            self._log_handles[slug] = log_fh
            self._processes[slug] = proc
            self._started_at[slug] = time.time()
        if old_fh is not None:
            try:
                old_fh.close()
            except OSError:
                pass
        log.info("started %s pid=%s cwd=%s log=%s", spec.label, proc.pid, spec.cwd.name, log_path.name)
        return True

    def stop_service(self, slug: str) -> bool:
        spec = self._service_map.get(slug)
        if spec is None:
            raise KeyError(slug)

        with self._lock:
            proc = self._processes.get(slug)
        if proc is None or proc.poll() is not None:
            return False

        log.info("stopping %s pid=%s", slug, proc.pid)
        self._stop_process_tree(slug, proc)
        with self._lock:
            fh = self._log_handles.pop(slug, None)
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        return True

    def restart_service(self, slug: str) -> bool:
        self.stop_service(slug)
        return self.start_service(slug)

    @staticmethod
    def _stop_process_tree(slug: str, proc: subprocess.Popen[bytes]) -> None:
        """Stop one service and every child process it launched.

        ``Popen.terminate`` only stops its direct child on Windows.  Several services
        may in turn launch an application server or worker, which would otherwise be
        orphaned when KoreStack receives Ctrl+C.  The PID is one KoreStack created, so
        taskkill's tree scope remains limited to that service.
        """
        if os.name == "nt":
            try:
                result = subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout        = subprocess.DEVNULL,
                    stderr        = subprocess.DEVNULL,
                    check         = False,
                    creationflags = _hidden_windows_creation_flags(),
                )
                if result.returncode == 0:
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        log.warning("service tree for %s pid=%s did not exit after taskkill", slug, proc.pid)
                    return
            except OSError as exc:
                log.warning("taskkill failed for %s pid=%s: %s", slug, proc.pid, exc)

        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            log.warning("killing %s pid=%s (terminate timed out)", slug, proc.pid)
            proc.kill()
            proc.wait(timeout=5)

    def stop(self) -> None:
        self._refresh_stop.set()
        with self._lock:
            items = list(self._processes.items())

        def stop_one(item: tuple[str, subprocess.Popen[bytes]]) -> None:
            slug, proc = item
            if proc.poll() is not None:
                return
            log.info("stopping %s pid=%s", slug, proc.pid)
            self._stop_process_tree(slug, proc)

        with ThreadPoolExecutor(max_workers=len(items) or 1) as pool:
            list(pool.map(stop_one, reversed(items)))

        with self._lock:
            handles = list(self._log_handles.values())
            self._log_handles.clear()
        for fh in handles:
            try:
                fh.close()
            except OSError:
                pass
        self._refresh_thread.join(timeout=2)
        self._watch_thread.join(timeout=2)

    def _watch_loop(self) -> None:
        """Background thread: polls service .py files and auto-restarts on change."""
        cwd_to_slug: dict[Path, str] = {
            spec.cwd.resolve(): spec.slug for spec in self._services
        }

        def _scan() -> dict[Path, float]:
            result: dict[Path, float] = {}
            for cwd in (*cwd_to_slug, SUITE_ROOT / "KoreCommon", SUITE_ROOT / "KoreFile"):
                for py_file in cwd.rglob("*.py"):
                    if "__pycache__" in py_file.parts:
                        continue
                    try:
                        result[py_file] = py_file.stat().st_mtime
                    except OSError:
                        pass
            return result

        mtimes = _scan()
        while not self._refresh_stop.is_set():
            self._refresh_stop.wait(2.0)
            if self._refresh_stop.is_set():
                break
            new_mtimes = _scan()
            changed_slugs = changed_service_slugs(mtimes, new_mtimes, cwd_to_slug)
            mtimes = new_mtimes
            if changed_slugs:
                self._refresh_stop.wait(0.5)  # debounce cascading saves
                with self._lock:
                    running = {slug for slug, process in self._processes.items() if process.poll() is None}
                for slug in sorted(changed_slugs & running):
                    spec = self._service_map.get(slug)
                    label = spec.label if spec else slug
                    log.info("auto-restarting %s (source changed)", label)
                    timestamp = datetime.now().strftime("%Y/%m/%d %H:%M:%S")
                    print(f"[watcher] restarting {label} ({timestamp})...", flush=True)
                    try:
                        self.restart_service(slug)
                    except Exception as exc:
                        log.warning("auto-restart %s failed: %s", slug, exc)
                self.invalidate_snapshot_cache()

    def _refresh_loop(self) -> None:
        """Background thread: refreshes the probe cache every 3 seconds."""
        while not self._refresh_stop.is_set():
            try:
                fresh = self._compute_snapshot()
                with self._cache_lock:
                    self._snapshot_cache = fresh
            except Exception as exc:
                log.warning("snapshot refresh failed: %s", exc)
            self._refresh_stop.wait(3)

    def snapshot(self) -> dict[str, object]:
        """Return the most recently cached snapshot without performing probe I/O."""
        with self._cache_lock:
            return self._snapshot_cache

    def _initial_snapshot(self) -> dict[str, object]:
        entries = [
            {
                "slug": spec.slug,
                "label": spec.label,
                "iconKey": spec.slug,
                "description": spec.description,
                "url": spec.url,
                "healthUrl": spec.health_url,
                "host": urllib.parse.urlparse(spec.url).hostname or "-",
                "port": urllib.parse.urlparse(spec.url).port or "-",
                "cwd": str(spec.cwd.relative_to(SUITE_ROOT)),
                "running": False,
                "reachable": False,
                "readiness": "unknown",
                "status": "awaiting background probe",
                "pid": None,
                "returncode": None,
                "uptimeSec": None,
            }
            for spec in self._services
        ]
        return self._snapshot_payload(entries)

    def _snapshot_payload(self, entries: list[dict[str, object]]) -> dict[str, object]:
        running_count = sum(1 for entry in entries if entry["running"])
        reachable_count = sum(1 for entry in entries if entry["reachable"])
        ready_count = sum(1 for entry in entries if entry.get("readiness") == "ready")
        degraded_count = sum(1 for entry in entries if entry.get("readiness") == "degraded")
        return {
            "stack": {
                "label": "KoreStack",
                "root": str(SUITE_ROOT),
                "configPath": str(SUITE_CONFIG_FILE),
                "uiElementsMounted": get_ui_assets_dir().exists(),
                "services": [spec.slug for spec in self._services],
                "metrics": {
                    "selected": len(entries),
                    "running": running_count,
                    "reachable": reachable_count,
                    "ready": ready_count,
                    "degraded": degraded_count,
                },
                "paths": {k: str(self._stack_paths[k]) for k in ("path config", "dataroot", "datacontrol", "datauser")},
            },
            "services": entries,
        }

    def _compute_snapshot(self) -> dict[str, object]:
        entries: list[dict[str, object]] = []
        with self._lock:
            processes = dict(self._processes)

        def _probe_one(spec: ServiceSpec) -> tuple[str, bool, str, str]:
            reachable, readiness, detail = probe_service_health(
                spec.health_url,
                timeout=service_health_timeout(spec),
            )
            return spec.slug, reachable, readiness, detail

        with ThreadPoolExecutor(max_workers=len(self._services) or 1) as pool:
            probe_results: dict[str, tuple[bool, str, str]] = {}
            for slug, reachable, readiness, detail in pool.map(_probe_one, self._services):
                probe_results[slug] = (reachable, readiness, detail)

        for spec in self._services:
            proc = processes.get(spec.slug)
            running = proc is not None and proc.poll() is None
            reachable, readiness, detail = probe_results.get(
                spec.slug,
                (False, "unreachable", "unknown"),
            )
            parsed = urllib.parse.urlparse(spec.url)
            started_at = self._started_at.get(spec.slug)
            entries.append(
                {
                    "slug": spec.slug,
                    "label": spec.label,
                    "iconKey": spec.slug,
                    "description": spec.description,
                    "url": spec.url,
                    "healthUrl": spec.health_url,
                    "host": parsed.hostname or "-",
                    "port": parsed.port or "-",
                    "cwd": str(spec.cwd.relative_to(SUITE_ROOT)),
                    "running": running,
                    "reachable": reachable,
                    "readiness": readiness,
                    "status": detail,
                    "pid": proc.pid if running else None,
                    "returncode": None if proc is None or running else proc.returncode,
                    "uptimeSec": round(time.time() - started_at, 1) if running and started_at else None,
                }
            )

        return self._snapshot_payload(entries)


def print_snapshot(snapshot: dict[str, object]) -> None:
    print("KoreStack status")
    for service in snapshot["services"]:
        state = str(service.get("readiness") or ("starting" if service["running"] else "unreachable"))
        print(f"  {service['label']:<6} {state:<8} pid={service['pid'] or '-':<6} probe={service['status']:<16} url={service['url']}")


def _get_stack_service_config(config: dict) -> dict:
    services_cfg = config.get("services") if isinstance(config.get("services"), dict) else {}
    stack_cfg = services_cfg.get("korestack") if isinstance(services_cfg.get("korestack"), dict) else {}
    if stack_cfg:
        return stack_cfg
    return services_cfg.get("suite") if isinstance(services_cfg.get("suite"), dict) else {}


def _bootstrap_data_dirs(stack_paths: dict[str, Path]) -> None:
    """Create every directory the suite needs before any child process starts.

    Uses parents=True and exist_ok=True throughout so this is always safe to
    call — it is a no-op when the directories already exist, and on a fresh
    install it builds the full tree in one shot.
    """
    dc = stack_paths["datacontrol"]
    du = stack_paths["datauser"]
    kd = stack_paths["koredata_data"]
    fresh = not dc.exists()

    dirs = [
        dc,
        du,
        # KoreChat
        stack_paths["conversation_data"],
        # KoreComms
        stack_paths["comms_data"],
        # KoreAgent
        stack_paths["koreagent_data"],
        stack_paths["koreagent2_data"],
        # KoreData gateway + sub-services
        kd,
        kd / "Feeds",
        kd / "Library",
        kd / "Reference",
        kd / "RAG",
        kd / "Graph",
        # KoreDocs
        stack_paths["koredocs"],
        # Shared datacontrol tree
        dc / "logs",
        dc / "schedules",
        stack_paths["korecron"],
        stack_paths["koretest2"],
        stack_paths["koreunittest"],
        dc / "chatsessions",
        dc / "chatsessions" / "named",
        # User data
        stack_paths["docs_data"],
    ]

    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)

    if fresh:
        print(
            f"Fresh install: created data directories under\n"
            f"  datacontrol: {dc}\n"
            f"  datauser:    {du}",
            flush=True,
        )


def main() -> int:
    args = parse_args()
    suite_config = load_suite_config()
    all_services = build_services(suite_config)
    services = resolve_services(args.services, all_services)
    child_env = build_child_env(suite_config)
    stack_paths = get_stack_paths(suite_config)

    _bootstrap_data_dirs(stack_paths)

    log_dir = STACK_ROOT / "logs"
    setup_logging(log_dir)

    network_cfg = suite_config.get("network") if isinstance(suite_config.get("network"), dict) else {}
    stack_cfg = _get_stack_service_config(suite_config)
    dashboard_host = args.host or str(network_cfg.get("host") or "127.0.0.1")
    dashboard_port = args.ui_port or stack_cfg.get("port")
    if dashboard_port is None:
        raise RuntimeError("Missing services.korestack.port in config/korestack_config.json")
    dashboard_port = int(dashboard_port)
    watchdog_host = "127.0.0.1" if dashboard_host in {"0.0.0.0", "::"} else dashboard_host
    child_env["KORESTACK_HEALTH_URL"]                 = f"http://{watchdog_host}:{dashboard_port}/health"
    child_env["KORESTACK_WATCHDOG_INTERVAL_SECONDS"]  = "3"
    child_env["KORESTACK_WATCHDOG_FAILURES"]          = "3"
    child_env["KORESTACK_WATCHDOG_GRACE_SECONDS"]     = "30"
    manager = StackManager(services, child_env, stack_paths, log_dir)
    agent_spec       = all_services.get("koreagent2")
    agent_status_url = (
        f"{agent_spec.url.rstrip('/')}/api/status/llm"
        if agent_spec is not None
        else "http://127.0.0.1:29622/api/status/llm"
    )
    ollama_control   = OllamaControl(agent_status_url, log_dir)
    stop_event = threading.Event()

    def _signal_handler(signum: int, _frame) -> None:
        if not stop_event.is_set():
            print("\nStopping KoreStack...", flush=True)
        stop_event.set()

    signal.signal(signal.SIGINT, _signal_handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _signal_handler)

    if args.command == "status":
        print_snapshot(manager.snapshot())
        return 0

    if args.dry_run:
        print("KoreStack dry run")
        for spec in services:
            print(f"  {spec.label:<6} {spec.cwd / spec.script} -> {spec.url}")
        print(f"  korestack http://{dashboard_host}:{dashboard_port}/")
        return 0

    dashboard_thread = threading.Thread(
        target=serve_dashboard,
        args=(manager, dashboard_host, dashboard_port, stop_event),
        kwargs={
            "stack_static_dir": STACK_STATIC_DIR,
            "ui_assets_dir": get_ui_assets_dir(),
            "service_url_aliases": SERVICE_URL_ALIASES,
            "probe_http_with_retry": probe_http_with_retry,
            "suite_config": suite_config,
            "ollama_control": ollama_control,
        },
        daemon=True,
    )
    dashboard_thread.start()

    print("Starting...", flush=True)
    try:
        manager.start(stop_event)
        if stop_event.is_set():
            return 0
        print(f"\nKoreStack: http://{dashboard_host}:{dashboard_port}/\n", flush=True)
        if args.open_browser:
            webbrowser.open(f"http://{dashboard_host}:{dashboard_port}/")
        while not stop_event.is_set():
            time.sleep(0.5)
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        stop_event.set()
        ollama_control.close()
        manager.stop()
        if dashboard_thread is not None:
            dashboard_thread.join(timeout=2)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
