"""Static checks shared by the editor and unattended runs. Never execute user code here."""
import ast
import re
from collections import defaultdict

from .templates import current_wiki_code

PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_-]+)\}")
OUTPUTS = {
    "agent2": {"response", "prompt", "session_id", "run_id", "completion_tokens", "elapsed_ms"},
    "llm":    {"response", "prompt", "model", "prompt_tokens", "completion_tokens", "tokens_per_second"},
    "judge":  {"verdict", "probability", "threshold", "question", "model"},
}


def execution_order(network: dict) -> list[str]:
    node_ids = [node["id"] for node in network["nodes"]]
    outgoing: dict[str, list[str]] = defaultdict(list)
    incoming: dict[str, int] = {node_id: 0 for node_id in node_ids}
    links = [(edge["source_node"], edge["target_node"]) for edge in network["edges"]]
    links.extend(
        (trigger["source_node"], trigger["target_node"])
        for trigger in network.get("triggers", [])
        if trigger.get("target_node")
    )
    for source, target in links:
        outgoing[source].append(target)
        incoming[target] += 1
    rank = {node["id"]: (node["order"] if node.get("order") is not None else float("inf"), index) for index, node in enumerate(network["nodes"])}
    ready = [node_id for node_id in node_ids if incoming[node_id] == 0]
    ordered: list[str] = []
    while ready:
        ready.sort(key=rank.__getitem__)
        node_id = ready.pop(0)
        ordered.append(node_id)
        for target in outgoing[node_id]:
            incoming[target] -= 1
            if incoming[target] == 0:
                ready.append(target)
    if len(ordered) != len(node_ids):
        raise ValueError("Network contains a cycle; execution requires a directed acyclic graph")
    return ordered


def check_block(node, available, *, dynamic=False):
    """Available names have a default, an upstream connection or a manual value."""
    issues = []
    kind   = node.get("kind", "python")
    ports  = {port["name"] for port in node.get("inputs", [])}

    def report(message, severity="error"):
        issues.append(dict(node_id=node["id"], label=node.get("label") or node["id"],
                           severity=severity, message=message))

    if kind == "python":
        # Mirror the worker's function wrapper, including its early return support.
        try:
            tree = ast.parse(current_wiki_code(node.get("code", "")))
            wrapper = ast.parse("def __node__():\n    pass")
            if tree.body:
                wrapper.body[0].body = tree.body
            compile(wrapper, "<block>", "exec")
        except (SyntaxError, ValueError) as exc:
            report(f"Python line {getattr(exc, 'lineno', '?')} — {getattr(exc, 'msg', str(exc))}")
        for name in sorted(ports - available):
            report(f"Input {name} has no source or default and may receive None.", "warning")
        return issues

    key = "question" if kind == "judge" else "prompt_template"
    template = node.get("config", {}).get(key, "")
    if not template.strip():
        report("Enter a question." if kind == "judge" else "Enter a prompt.")
    if kind == "agent2" and template.lstrip().startswith("/"):
        report("Agent2 blocks accept tasks only. Slash commands are disabled.")
    for name in sorted(set(PLACEHOLDER.findall(template))):
        if name not in ports:
            report(f"Add an input for {{{name}}}.")
        elif name not in available:
            report(f"Connect {name} or supply a value.", "warning" if dynamic else "error")
    for port in node.get("outputs", []):
        if port["name"] not in OUTPUTS[kind]:
            report(f"Unsupported output {port['name']}. Available outputs are {', '.join(sorted(OUTPUTS[kind]))}.")
    return issues


def check_graph(network, *, order=None):
    issues = []
    try:
        if order is None:
            execution_order(network)
    except ValueError as exc:
        issues.append(dict(severity="error", message=str(exc)))
    if not network["nodes"]:
        issues.append(dict(severity="error", message="Add a block before running the network."))
    sources = {(e["target_node"], e["target_port"]) for e in network["edges"]}
    targets = {t["target_node"] for t in network.get("triggers", []) if t["name"] != "next"}
    for node in network["nodes"]:
        available = {p["name"] for p in node["inputs"]
                     if p.get("default") is not None or (node["id"], p["name"]) in sources}
        issues.extend(check_block(node, available, dynamic=node["id"] in targets))
    return issues


def require_valid(issues):
    errors = [f"{item.get('label', 'Network')} — {item['message']}"
              for item in issues if item["severity"] == "error"]
    if errors:
        raise ValueError("\n".join(errors))
