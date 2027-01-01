"""Read-only observations for persistent tasks. Never run or publish a network."""
import json
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import urlopen

from KoreCommon.datauser_fs import file_etag, resolve_datauser_path
from KoreCommon.suite_paths import get_suite_urls_map


def _service_url(service):
    url = get_suite_urls_map().get(service)
    if not url:
        raise OSError(f"{service} is not configured")
    return url


def _get(service, route):
    with urlopen(urljoin(_service_url(service), route), timeout=5) as response:
        return json.load(response)


def network_choices():
    data = _get("koreagentnetwork", "/api/networks")
    return {"url": _service_url("koreagentnetwork"), "networks": data["networks"]}


def network_summary(network_id):
    run = _get("koreagentnetwork", f"/api/networks/{network_id}/state").get("run")
    if not run or run.get("network_id") != network_id or not run.get("nodes"):
        raise ValueError("The selected network has no saved execution to inspect.")
    return {
        "network_id": network_id,
        "ok": run.get("ok"),
        "elapsed_seconds": run.get("elapsed_seconds"),
        "nodes": {name: {"status": result.get("status"), "error": str(result.get("error") or "")[:300]}
                  for name, result in run["nodes"].items()},
    }


def observe(task, root: Path):
    """Return a comparison key and bounded evidence; a missing file is a valid baseline."""
    if task.get("watch_feed"):
        entries = _get("korefeed", "/api/incoming-entries?limit=20")
        if not isinstance(entries, list):
            raise ValueError("KoreFeed did not return an incoming entry list.")
        latest = entries[0]["incoming_id"] if entries else None
        headlines = []
        for item in entries:
            if item["incoming_id"] == task.get("baseline"):
                break
            headlines.append(f'{item["domain"]}: {str(item["headline"])[:180]}')
        return latest, "KoreFeed incoming entries (latest 20): " + "\n".join(headlines)
    name = task["watch_path"]
    path = resolve_datauser_path(name, root_dir=root)
    if path.is_dir():
        raise ValueError("Choose a file rather than a directory to monitor.")
    try:
        signature = file_etag(path)
    except FileNotFoundError:
        signature = "absent"
    return signature, f"{name}: {signature}"
