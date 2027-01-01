"""Process identity shared by the two Agent web hosts."""
import os


AGENT2 = os.environ.get("KOREAGENT_VERSION") == "2"
VERSION = 2 if AGENT2 else 1
LABEL = "KoreAgent2" if AGENT2 else "KoreAgent"
WEBCHAT_PREFIX = "webchat2_" if AGENT2 else "webchat_"


def chat_path(path: str) -> str:
    if not path.removeprefix("/api").startswith("/conversations"):
        return path
    return f"{path}{'&' if '?' in path else '?'}agent_version={VERSION}"


def chat_payload(path: str, payload: dict) -> dict:
    if path.removeprefix("/api") == "/conversations" and AGENT2:
        return {**payload, "agent_version": VERSION}
    return payload
