"""Run a paired workspace comparison through the configured hub without switching models."""
import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "KoreAgent" / "app")]
os.environ.setdefault("KORESTACK_ROOT", str(ROOT))

import korellm_client
from persistent_tasks import TaskRequest, TaskStore
from task_workspace import digest, sources
from workspace_worker import infer


def run(folder, label, model, brief, wait, records):
    start = time.monotonic()
    store = TaskStore(folder, folder)
    store.start()
    task = store.create(TaskRequest(mode="workspace", reasoning=label, **brief), snapshot=records)
    calls = []

    def measured(task, row, messages, limit):
        if korellm_client.request("config").get("chat_model") != model:
            raise SystemExit("The configured model changed. Stop rather than mix model measurements.")
        before = time.monotonic()
        reply = infer(task, row, messages, limit)
        if reply.get("model") and reply["model"] != model:
            raise SystemExit("Provider returned a different model.")
        calls.append(dict(step=row["kind"], seconds=round(time.monotonic()-before, 3),
                          call=reply.get("call_id"), input=reply.get("prompt_tokens"), output=reply.get("completion_tokens")))
        return reply

    while True:
        store.execute(task["id"], measured)
        task = store.detail(task["id"])
        if task["status"] != "sleeping":
            break
        delay = max(0, task["due"] - time.time())
        if time.monotonic() - start + delay > wait:
            break
        time.sleep(delay)
    result = {key: task[key] for key in ("status", "cycles", "tokens_used", "active_seconds", "outputs", "activity")}
    result.update(elapsed=round(time.monotonic()-start, 2), calls=calls,
                  metrics=task["workspace"].get("metrics"))
    (folder / "measurements.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(label, task["status"], task["cycles"], "calls,", task["tokens_used"], "tokens", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("brief", type=Path, help="JSON with objective, criteria and optional source_path under datauser")
    parser.add_argument("destination", type=Path, help="New directory for the two measurements")
    parser.add_argument("--strategy", choices=("proposal", "investigation"), default="proposal")
    parser.add_argument("--reverse", action="store_true", help="Run the structured arm first")
    parser.add_argument("--seconds", default=1800, type=int, help="Elapsed allowance per arm")
    args = parser.parse_args()
    korellm_client.configure()
    model = korellm_client.request("config")["chat_model"]
    brief = json.loads(args.brief.read_text(encoding="utf-8-sig"))
    brief.setdefault("interval", 1)
    brief.setdefault("max_total_tokens", 50000)
    brief.setdefault("max_cycles", 60)
    if {"network_id", "mode", "reasoning", "deadline", "kind"} & brief.keys():
        parser.error("Use a workspace brief with fixed local inputs and no external network, deadline or strategy.")
    TaskRequest(mode="workspace", reasoning=args.strategy, **brief)
    from KoreCommon.datauser_fs import get_datauser_root
    records = list(sources(get_datauser_root(), brief.get("source_path")))
    if brief.get("source_path") and not records:
        parser.error("Source is empty.")
    args.destination.mkdir(parents=True)
    metadata = dict(model=model, brief=brief, seconds=args.seconds, sources=[(n, digest(v)) for n, v in records])
    (args.destination / "conditions.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    labels = ["standard", args.strategy]
    if args.reverse:
        labels.reverse()
    for label in labels:
        folder = args.destination / label
        folder.mkdir()
        run(folder, label, model, brief, args.seconds, records)


if __name__ == "__main__":
    main()
