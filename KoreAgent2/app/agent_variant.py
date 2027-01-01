"""KoreAgent2 service identity and immutable KoreChat scope."""
VERSION = 2
LABEL = "KoreAgent2"
WEBCHAT_PREFIX = "webchat2_"


def chat_path(path: str) -> str:
    if not path.removeprefix("/api").startswith("/conversations"):
        return path
    return f"{path}{'&' if '?' in path else '?'}agent_version={VERSION}"


def chat_payload(path: str, payload: dict) -> dict:
    if path.removeprefix("/api") == "/conversations":
        return {**payload, "agent_version": VERSION}
    return payload
