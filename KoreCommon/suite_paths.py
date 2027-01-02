from __future__ import annotations

# ====================================================================================================
# MARK: OVERVIEW
# ====================================================================================================
# Shared suite path and KoreData service-configuration helpers.
#
# Centralises suite-root discovery, well-known suite data paths, and the
# KoreData-specific service config/url resolution that was previously housed
# under KoreData/CommonCode/config.py.
# MARK: FUNCTIONS
# Function inventory:
# - get_workspace_root: Returns workspace root for this module.
# - get_suite_root: Returns suite root for this module.
# - get_suite_config_file: Returns suite config file for this module.
# - _read_json_file: Implements the  read json file operation for this module.
# - load_suite_config: Loads suite config for this module.
# - _load_paths_config: Implements the  load paths config operation for this module.
# - _resolve_configured_root: Implements the  resolve configured root operation for this module.
# - get_suite_dataroot_dir: Returns suite dataroot dir for this module.
# - get_suite_datacontrol_dir: Returns suite datacontrol dir for this module.
# - get_suite_datauser_dir: Returns suite datauser dir for this module.
# - get_suite_backup_dir: Returns suite backup dir for this module.
# - get_koredata_dir: Returns koredata dir for this module.
# - get_required_local_datacontrol_dir: Returns required local datacontrol dir for this module.
# - load_config: Loads config for this module.
# - get_suite_urls_map: Returns suite urls map for this module.
# - _port: Implements the  port operation for this module.
# ====================================================================================================

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any


@lru_cache(maxsize=1)
def get_workspace_root() -> Path:
    return Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def get_suite_root() -> Path:
    env_root = os.environ.get("KORE_SUITE_ROOT", "").strip()
    if env_root:
        return Path(env_root).resolve()

    workspace_root = get_workspace_root().resolve()
    parent         = workspace_root.parent
    if (parent / "config" / "korestack_config.json").exists():
        return parent.resolve()
    return workspace_root


@lru_cache(maxsize=1)
def get_suite_config_file() -> Path:
    configured = os.environ.get("KORE_SUITE_CONFIG", "").strip()
    if configured:
        return Path(configured).resolve()
    return (get_suite_root() / "config" / "korestack_config.json").resolve()


def _read_json_file(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    return data if isinstance(data, dict) else {}


@lru_cache(maxsize=1)
def load_suite_config() -> dict[str, Any]:
    cfg_path = get_suite_config_file()
    if not cfg_path.exists():
        return {}
    return _read_json_file(cfg_path)


@lru_cache(maxsize=1)
def _load_paths_config() -> dict[str, Any]:
    raw   = load_suite_config()
    paths = raw.get("paths")
    return dict(paths) if isinstance(paths, dict) else {}


def _resolve_configured_root(key: str) -> Path | None:
    raw_value = _load_paths_config().get(key)
    if not isinstance(raw_value, str):
        return None

    cleaned = raw_value.strip()
    if not cleaned:
        return None

    candidate = Path(cleaned)
    if any(part.lower() == "absolutepath" for part in candidate.parts):
        return None
    if not candidate.is_absolute():
        candidate = get_suite_root() / candidate
    return candidate.resolve()


def get_suite_dataroot_dir() -> Path:
    env_path = os.environ.get("KORE_SUITE_DATAROOT", "").strip()
    if env_path:
        return Path(env_path).resolve()

    configured = _resolve_configured_root("dataroot")
    if configured is not None:
        return configured
    return get_suite_root()


def get_suite_datacontrol_dir() -> Path:
    env_path = os.environ.get("KORE_SUITE_DATACONTROL", "").strip()
    if env_path:
        return Path(env_path).resolve()
    return (get_suite_dataroot_dir() / "datacontrol").resolve()


def get_suite_datauser_dir() -> Path:
    env_path = os.environ.get("KORE_SUITE_DATAUSER", "").strip()
    if env_path:
        return Path(env_path).resolve()
    return (get_suite_dataroot_dir() / "datauser").resolve()


def get_suite_backup_dir() -> Path:
    env_path = os.environ.get("KORE_SUITE_BACKUP", "").strip()
    if env_path:
        return Path(env_path).resolve()
    configured = _resolve_configured_root("backupdir")
    if configured is None:
        raise RuntimeError(
            "Set paths.backupdir in config/korestack_config.json or KORE_SUITE_BACKUP "
            "to an external backup directory."
        )
    return configured


def get_koredata_dir() -> Path:
    env_path = os.environ.get("KOREDATA_DATA_DIR", "").strip()
    if env_path:
        return Path(env_path).resolve()
    return (get_suite_datacontrol_dir() / "koredata").resolve()


def get_required_local_datacontrol_dir() -> Path:
    configured = _resolve_configured_root("dataroot")
    if configured is None:
        raise RuntimeError("KoreGraph requires paths.dataroot to be set in config/korestack_config.json.")
    return (configured / "datacontrol").resolve()


_DATA_SUBSERVICE_OFFSETS: dict[str, int] = {
    "korefeed":      1,
    "korelibrary":   2,
    "korerag":       3,
    "korereference": 4,
    "korescrape":    5,
    "koregraph":     6,
    "koretex":       17,
}


def load_config(section: str, defaults: dict[str, Any]) -> dict[str, Any]:
    """Load a KoreData service config from the suite config file."""
    result = dict(defaults)
    raw    = load_suite_config()
    offset = _DATA_SUBSERVICE_OFFSETS.get(section)
    if not raw:
        return result

    host = raw.get("network", {}).get("host")
    if host is not None:
        result["host"] = host

    if "log_level" in raw:
        result["log_level"] = raw["log_level"]

    if offset is not None:
        data_port = raw.get("services", {}).get("koredatagateway", {}).get("port")
        if data_port is not None:
            result["port"] = data_port + offset

    port = raw.get("services", {}).get(section, {}).get("port")
    if port is not None:
        result["port"] = port

    service_cfg = raw.get(section, {})
    if isinstance(service_cfg, dict):
        result.update(service_cfg)

    if result.get("port") is None:
        raise RuntimeError(f"Missing services.{section}.port in config/korestack_config.json.")

    return result


def get_suite_urls_map() -> dict[str, str]:
    normalized: dict[str, str] = {}
    env_urls = os.environ.get("KORE_SUITE_URLS", "").strip()
    if env_urls:
        try:
            parsed = json.loads(env_urls)
            if isinstance(parsed, dict) and parsed:
                for key, value in parsed.items():
                    name = str(key).strip().lower()
                    url = str(value).strip()
                    if name and name != "koreagent" and url:
                        normalized[name] = url
        except Exception:
            pass

    raw      = load_suite_config()
    host     = str(raw.get("network", {}).get("host") or "127.0.0.1").strip() or "127.0.0.1"
    services = raw.get("services", {}) if isinstance(raw.get("services"), dict) else {}

    def _port(name: str) -> int | None:
        value = services.get(name, {}).get("port")
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    urls: dict[str, str] = {}
    port_map = {
        "korestack":       _port("korestack"),
        "korellm":         _port("korellm"),
        "koredirect":      _port("koredirect"),
        "koreagentlab":    _port("koreagentlab"),
        "koreagent2":      _port("koreagent2"),
        "korechat":        _port("korechat"),
        "koredata":        _port("koredatagateway"),
        "koredatagateway": _port("koredatagateway"),
        "koredocs":        _port("koredocs"),
        "korecode":        _port("korecode"),
        "korecomms":       _port("korecomms"),
        "koreliveweb":     _port("koreliveweb"),
        "korefeed":        _port("korefeed"),
        "korelibrary":     _port("korelibrary"),
        "korereference":   _port("korereference"),
        "korerag":         _port("korerag"),
        "korescrape":      _port("korescrape"),
        "koregraph":       _port("koregraph"),
        "koretex":         _port("koretex"),
        "korecron":        _port("korecron"),
        "koretest2":       _port("koretest2"),
        "koreagentnetwork": _port("koreagentnetwork"),
        "koreunittest":    _port("koreunittest"),
    }

    for name, port in port_map.items():
        if port is None:
            continue
        service_host = host
        if name in {"korellm", "koredirect", "koreagent2", "koreagentlab"}:
            if services[name].get("enabled") is False:
                continue
            service_host = str(services[name].get("host") or host).strip()
        base_url = f"http://{service_host}:{port}"
        urls[name] = f"{base_url}/ui" if name in {"korellm", "koredirect", "korechat", "koredocs", "korecode"} else f"{base_url}/"

    return {**urls, **normalized}
