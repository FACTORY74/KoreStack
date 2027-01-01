import json
from agent_variant import WEBCHAT_PREFIX, chat_path, chat_payload
import threading
import urllib.error
import urllib.parse
import urllib.request

import sessions.korechat_client as koreconv_client
from sessions.runtime import get_active_session_id

_KC_TIMEOUT = 8

_SESSION_FILE_CWD:     dict[str, str]       = {}
_FILE_CWD_FETCHED:     set[str]             = set()
_SESSION_LOCK = threading.Lock()

def _resolve_session_id(session_id: str | None = None) -> str:
    cleaned = str(session_id or "").strip()
    return cleaned or get_active_session_id()


def _session_external_id(session_id: str) -> str:
    return f"{WEBCHAT_PREFIX}{session_id}"


def kc_request_json(path: str, *, method: str = "GET", payload: dict | None = None) -> dict | list | None:
    base = koreconv_client.get_base_url()
    if not base:
        return None
    req = urllib.request.Request(
        f"{base}{chat_path(path)}",
        data=json.dumps(chat_payload(path, payload)).encode("utf-8") if payload is not None else None,
        method=method,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=_KC_TIMEOUT) as resp:
            if resp.status == 204:
                return None
            raw = resp.read().decode("utf-8").strip()
            return json.loads(raw) if raw else None
    except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError):
        return None


def fetch_conversation_for_session(session_id: str) -> dict | None:
    if not session_id:
        return None
    if session_id.startswith("kc_conv_"):
        raw_id = session_id[len("kc_conv_"):].strip()
        if raw_id.isdigit():
            result = kc_request_json(f"/conversations/{raw_id}")
            return result if isinstance(result, dict) else None
        return None
    external_id = urllib.parse.quote(_session_external_id(session_id), safe="")
    result = kc_request_json(f"/conversations/by-external-id/{external_id}")
    return result if isinstance(result, dict) else None


def ensure_conversation_for_session(session_id: str) -> dict | None:
    existing = fetch_conversation_for_session(session_id)
    if existing is not None or not session_id or session_id.startswith("kc_conv_"):
        return existing
    created = kc_request_json(
        "/conversations",
        method="POST",
        payload={
            "channel_type": "webchat",
            "subject": f"Webchat {session_id}",
            "protected": False,
            "external_id": _session_external_id(session_id),
        },
    )
    return created if isinstance(created, dict) else fetch_conversation_for_session(session_id)


def get_file_cwd(session_id: str | None = None) -> str:
    """Return this conversation's persisted datauser-relative virtual directory."""
    resolved_session_id = _resolve_session_id(session_id)
    if not resolved_session_id:
        return ""
    with _SESSION_LOCK:
        if resolved_session_id in _FILE_CWD_FETCHED:
            return _SESSION_FILE_CWD.get(resolved_session_id, "")

    cwd = ""
    conversation = fetch_conversation_for_session(resolved_session_id)
    if isinstance(conversation, dict):
        cwd = str(conversation.get("file_cwd") or "").strip().replace("\\", "/").strip("/")
    with _SESSION_LOCK:
        _SESSION_FILE_CWD[resolved_session_id] = cwd
        _FILE_CWD_FETCHED.add(resolved_session_id)
    return cwd


def set_file_cwd(path: str, session_id: str | None = None) -> str:
    """Persist one validated datauser-relative virtual directory for this conversation."""
    resolved_session_id = _resolve_session_id(session_id)
    cwd                 = str(path or "").strip().replace("\\", "/").strip("/")
    if not resolved_session_id:
        return cwd
    with _SESSION_LOCK:
        _SESSION_FILE_CWD[resolved_session_id] = cwd
        _FILE_CWD_FETCHED.add(resolved_session_id)

    conversation = ensure_conversation_for_session(resolved_session_id)
    if isinstance(conversation, dict) and conversation.get("id") is not None:
        patched = kc_request_json(
            f"/conversations/{int(conversation['id'])}",
            method  = "PATCH",
            payload = {"file_cwd": cwd},
        )
        if not isinstance(patched, dict):
            raise RuntimeError("could not persist the current directory in KoreChat")
    return cwd
