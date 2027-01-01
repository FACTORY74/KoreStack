"""Single dispatch boundary for interactive turns.

Only names actually advertised in the current request can reach the executor.
Neither a model-generated group nor a stored tool name can bypass this check.
"""
import json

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


class Actions:
    page_size = 6500

    def __init__(self, menu, original, log):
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

    def definitions(self, *, include_reader=True):
        definitions = self.menu.definitions(self.attempts.blocked)
        if self.fragments and include_reader:
            definitions.append(dict(type="function", function=dict(
                name="read_result", description="Read another section of a long result from this turn.",
                parameters=dict(type="object", required=["result", "offset"], properties=dict(
                    result=dict(type="integer"), offset=dict(type="integer", minimum=0))))))
        return definitions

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

    def preview(self, number):
        return self.page(number, 0)

    def read_result(self, args):
        return self.page(args["result"], args["offset"])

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
                hint = " Use open_tools to switch capabilities." if "open_tools" in offered else ""
                raise ValueError(f"{name} unavailable. Exact functions: {', '.join(offered)}.{hint}")
            check_array_limits(name, args, definitions)
            missing = set(offered[name].get("parameters", {}).get("required", [])) - args.keys()
            if missing:
                raise ValueError(f"Missing arguments for {name}: {', '.join(sorted(missing))}")
            key = tool_call_fingerprint(dict(function=dict(name=name, arguments=args)))
            if name == "open_tools":
                before = self.menu.opened
                selected = self.menu.select(args.get("groups"))
                if before == self.menu.opened:
                    raise ValueError("These groups are already open. Call a specific function.")
                self.failures = 0
                self.log(f"[route] switched to {self.menu.opened}")
                return "Available next round: " + ", ".join(selected)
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
