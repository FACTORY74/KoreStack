"""Mechanical validation of citations in the current run."""
import re


def citation_problem(outputs, candidate: str) -> str:
    """Compare links with the successful tool outputs for this turn."""
    reads = [out for out in outputs if not out.is_error]
    if not reads:
        return "No successful tool output is available to support citations."

    def urls(text):
        return {url.rstrip(".,;:!?)") for url in re.findall(r"""https?://[^\s<>"'\]]+""", text)}

    links = urls(candidate)
    evidence = set()
    for out in reads:
        evidence.update(urls(str(out.result)))
    if links - evidence:
        return "A citation URL was absent from the retrieved evidence. Use exact returned URLs only."
    if evidence and not links:
        return "Include the exact source URLs returned by the tools alongside the supported claims."
    return ""
