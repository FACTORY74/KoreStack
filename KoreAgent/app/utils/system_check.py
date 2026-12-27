"""Measure system memory during one generation using KoreLLM's configured model."""

import argparse
import statistics
import sys
import threading
import time
from pathlib import Path

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from utils.workspace_utils import trunc
import korellm_client


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ctx", type=int, help="Optional context window size.")
    args = parser.parse_args()
    print(f"KoreLLM: {korellm_client.get_active_host()}")
    print(f"Chat model: {korellm_client.request('config')['chat_model']}")
    samples = []
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            samples.append(psutil.virtual_memory().used)
            stop.wait(0.25)

    worker = threading.Thread(target=sample)
    worker.start()
    try:
        time.sleep(2)
        baseline = statistics.median(samples)
        response = korellm_client.generate("hello world", num_ctx=args.ctx)
        time.sleep(2)
    finally:
        stop.set()
        worker.join()
    peak = max(samples)
    print(f"System RAM baseline: {baseline / 1024**3:.2f} GB")
    print(f"System RAM peak:     {peak / 1024**3:.2f} GB")
    print(f"System RAM delta:    {(peak - baseline) / 1024**3:.2f} GB")
    print(f"Request result:      OK - {trunc(response, 100)}")


if __name__ == "__main__":
    main()
