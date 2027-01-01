"""Single dispatch boundary for interactive turns.

Only names actually advertised in the current request can reach the executor.
Neither a model-generated group nor a stored tool name can bypass this check.
"""
import json
import re

from agent.orchestration.selection import check_array_limits
from agent.tool_runtime.recovery import normalize_tool_request, tool_call_fingerprint
from agent.tool_runtime.retrieval import RetrievalAttempts, SEARCHES
from skill_executor import build_catalog_gates, execute_tool_call
from tool_result import ToolCallResult
from working_data import auto_route_working_data_result
from working_data import working_data_save


def render(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)


def sources(result):
    """Compare durable source identities, never generated summaries or query keywords."""
    if not isinstance(result, dict) or not isinstance(result.get("results"), list):
        return set()
    return {str(row.get("url") or row.get("artifact_ref")) for row in result["results"]
            if isinstance(row, dict) and (row.get("url") or row.get("artifact_ref"))}


class TurnActions:
    def __init__(self, menu, original, log, prompt, num_ctx):
        self.prompt = prompt
        self.page_size = min(24000, max(6500, num_ctx // 2))
        self.menu      = menu
        self.original  = original
        self.log       = log
        self.gates     = build_catalog_gates(menu.payload)
        self.attempts  = RetrievalAttempts()
        self.outputs   = []
        self.calls     = {}
        self.evidence  = set()
        self.fragments = {}
        self.failures  = 0

    def fragment(self, number, offset):
        if type(number) is not int or number not in self.fragments:
            raise ValueError("Unknown result number.")
        text = self.fragments[number]
        if type(offset) is not int or not 0 <= offset < len(text):
            raise ValueError(f"Choose an offset from 0 to {len(text)-1}.")
        return text

    def page(self, number, offset):
        text = self.fragment(number, offset)
        end = offset + self.page_size
        note = f"\nMore available via read_result(result={number}, offset={end})." if end < len(text) else ""
        return text[offset:end] + note

    def definitions(self):
        definitions = self.menu.definitions(self.attempts.blocked)
        if self.fragments:
            definitions.append(dict(type="function", function=dict(
                name="read_result",
                description="Read a stored result by character offset or jump to a literal phrase, ignoring case. "
                            "With both, search from offset. No new lookup.",
                parameters=dict(type="object", required=["result"], properties=dict(
                    result=dict(type="integer", enum=list(self.fragments)),
                    offset=dict(type="integer", minimum=0),
                    query=dict(type="string", minLength=1))))))
        return definitions

    def preview(self, number):
        text = self.fragments[number]
        headings = []
        jump = None
        for match in re.finditer(r"(?<!=)==+ ([^=\r\n]{1,80}) ==+(?!=)", text):
            title = match[1].strip()
            if len(headings) < 80:
                headings.append(f"{match.start()}: {title}")
            if (jump is None and match.start() >= self.page_size // 2 and len(title) >= 3
                    and re.search(rf"\b{re.escape(title)}\b", self.prompt, re.IGNORECASE)):
                jump = match.start()
        header = f"Result {number}: {len(text)} characters. Use read_result with offset or query."
        if headings:
            header += "\nSection offsets: " + " | ".join(headings)[:2400]
        if jump is not None:
            self.log(f"[reader] result={number} matched section at offset={jump}")
            header += f"\n{text[:1200]}\n[Excerpt from offset {jump}; read from offset 0 for the beginning.]"
        return header + "\n" + self.page(number, jump or 0)

    def read_result(self, args):
        number = args["result"]
        offset = args.get("offset", 0)
        if "query" in args:
            text = self.fragment(number, offset)
            query = args["query"]
            if not isinstance(query, str) or not query.strip():
                raise ValueError("Supply a non-empty search phrase.")
            match = re.compile(re.escape(query), re.IGNORECASE).search(text, offset)
            if not match:
                return f"No match in result {number} from offset {offset}. Try another phrase."
            offset = max(offset, match.start() - 300)
        page = self.page(number, offset)
        self.log(f"[reader] result={number} offset={offset}")
        return f"Result {number} from offset {offset}:\n" + page

    def perform(self, call, definitions, step):
        fn = call.get("function", {})
        name = fn.get("name", "")
        args = fn.get("arguments", {})
        offered = {t["function"]["name"]: t["function"] for t in definitions}
        try:
            args = json.loads(args) if isinstance(args, str) else args
            if not isinstance(args, dict):
                raise ValueError("Arguments must be a JSON object.")
            name, args, _ = normalize_tool_request(name, args)
            if name not in offered:
                raise ValueError(f"{name} unavailable. Exact functions: {', '.join(offered)}.")
            check_array_limits(name, args, definitions)
            missing = set(offered[name].get("parameters", {}).get("required", [])) - args.keys()
            if missing:
                raise ValueError(f"Missing arguments for {name}: {', '.join(sorted(missing))}")
            key = tool_call_fingerprint(dict(function=dict(name=name, arguments=args)))
            if key in self.calls:
                raise ValueError(f"Already attempted in step {self.calls[key]}. Use the result or change approach.")
            if name == "read_result":
                page = self.read_result(args)
                self.calls[key] = step
                self.failures = 0
                return page
            notice = self.attempts.rate_limit_notice(name, args)
            if notice:
                raise ValueError(notice)
        except (TypeError, KeyError, ValueError) as exc:
            self.failures += 1
            self.log(f"[rejected] {exc}")
            return f"Not executed. {exc}"

        # Record attempts before dispatch. A transport exception does not prove
        # a write failed, so never blindly repeat an identical operation.
        self.calls[key] = step
        self.log(f"[call {step}] {name}({', '.join(args)})")
        try:
            output = execute_tool_call(name, args, self.menu.payload, self.original, self.gates, set(offered))
        except Exception as exc:
            output = ToolCallResult(tool=name, function=name, arguments=args, module="",
                                    status="error", result=str(exc), error=str(exc))
        self.outputs.append(output)
        self.attempts.record(name, key, output, step)
        text = render(output.result)
        if (name == "fetch_page_text" and isinstance(output.result, dict)
                and isinstance(output.result.get("content"), str) and not output.is_error):
            # Give the reader actual line breaks, not a single escaped JSON
            # string. Keep all metadata, including canonical URL and truncation.
            metadata = {k: v for k, v in output.result.items() if k != "content"}
            text = render(metadata) + "\n" + output.result["content"]
        self.log(f"[return {step}] {name} {output.status} {len(text)} chars | {text[:180]}")
        if output.is_error:
            self.failures += 1
            return "Operation failed. " + text[:1200]
        self.failures = 0

        # Show actual evidence directly. Large responses stay addressable by
        # number for this turn. Preserve existing collection workflows without
        # replacing the evidence with a manifest that forces another lookup.
        note = ""
        if name in SEARCHES:
            found = sources(output.result)
            if found and found <= self.evidence:
                note = "No new sources. Use a different channel for missing evidence.\n"
                self.log(f"[progress] {name} returned only previously seen sources")
            self.evidence.update(found)
        try:
            manifest = auto_route_working_data_result(name, args, output.result)
            if manifest:
                note += manifest.splitlines()[0] + "\n"
            elif name == "python_execute":
                working_data_save("_tc_python_execute", text)
        except Exception as exc:
            self.log(f"[working data] Could not retain result ({type(exc).__name__})")
        if len(text) > self.page_size:
            number = len(self.outputs)
            self.fragments[number] = text
            text = self.preview(number)
        return note + text
