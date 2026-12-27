"""Per-run research counts. Evidence, prompts and source identifiers stay out of telemetry."""
import json

import korellm_client


def summarise_research(outputs):
    mode, sources = None, set()
    attempts = failed = empty = covered = questions = 0
    for output in outputs:
        name = output.function
        data = output.result
        if isinstance(data, str) and data.lstrip().startswith("{"):
            try:
                data = json.loads(data)
            except ValueError:
                continue
        if not isinstance(data, dict):
            data = {}
        if name == "koredata_research":
            mode = "research"
            assessment = data.get("assessment", {})
            covered   += assessment.get("covered", 0)
            questions += assessment.get("queries", 0)
            searches = data.get("searches", [])
            attempts += max(1, len(searches))
            failed   += sum(s["status"] == "error" for s in searches) if searches else 1
            empty    += sum(s["status"] == "ok" and not any(s["counts"].values()) for s in searches)
        elif name in {"koredata_search", "koredata_search_recent", "koredata_savedsearch_run",
                      "korelibrary_search", "korefeed_search", "korereference_search", "korerag_search", "korescrape_search"}:
            mode = mode or "lookup"
            attempts += 1
            if output.is_error or data.get("error") or data.get("status") == "error":
                failed += 1
            elif data.get("results") == [] or output.result == []:
                empty += 1
        elif name.startswith("koredata_get_") and not output.is_error and not data.get("error"):
            key = output.arguments.get("refid") or output.arguments.get("book_id") or data.get("url")
            if key:
                sources.add(str(key))
        if name in {"koredata_research", "working_data_get"}:
            for row in data.get("results", []) or data.get("records", []):
                if isinstance(row, dict) and row.get("artifact_ref") and any(row.get(k) for k in ("passage", "page_text", "body", "content", "text")):
                    sources.add(row["artifact_ref"])
    if mode:
        return dict(mode=mode, tools=len(outputs), searches=attempts, failed=failed, empty=empty,
                    sources=len(sources), covered=covered, questions=questions)


def report_research(call_id, outputs, success, tokens, seconds):
    if call_id:
        summary = summarise_research(outputs)
        if summary:
            summary.update(success=success, tokens=tokens, seconds=round(seconds, 3))
            korellm_client.request(f"calls/{call_id}/research", "POST", summary, timeout=1)
