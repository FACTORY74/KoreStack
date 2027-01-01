def extract_result_fields(item: dict) -> tuple[str, str, str]:
    return item.get("title", ""), item.get("url", ""), item.get("snippet") or item.get("body", "")


def strip_cot_preamble(text: str) -> str:
    """Only strip explicitly delimited model reasoning. Preserve ordinary prose."""
    if text and text.lstrip().startswith("<think>"):
        _, separator, answer = text.partition("</think>")
        return answer.lstrip() if separator else ""
    return text
