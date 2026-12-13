"""Run versioned tests without persisting build results or reading local test additions."""
from concurrent.futures import ThreadPoolExecutor

from KoreUnitTest.service import _execute, cases


def main() -> int:
    suite = cases(include_local=False)
    if not suite:
        raise RuntimeError("No versioned test files discovered")
    total  = 0
    failed = []
    with ThreadPoolExecutor(max_workers=4) as workers:
        for case, (status, result) in zip(suite, workers.map(_execute, suite)):
            total += result.get("tests_run", 0)
            if status != "passed":
                failed.append(case["id"])
                print(case["id"], status, result.get("output", ""))
    print(f"{len(suite)} files, {total} tests, {len(failed)} failing files")
    return int(bool(failed) or total == 0)


if __name__ == "__main__":
    raise SystemExit(main())
