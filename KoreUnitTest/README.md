# KoreUnitTest

KoreUnitTest is the unit-test subsystem. It runs the Python tests of the codebase once per build and records the results, following the same pattern as KoreTest2.

## Role in the suite

KoreTest2 checks the stack end to end through its interfaces; KoreUnitTest checks internal code directly. Both are keyed by `SUITE_VERSION`, so every new build is re-verified, and both are reached from the landing page like any other subsystem.

## Test discovery

Versioned tests live in `Data/datacontrol/koreunittest/tests/<Area>/test_*.py`. The dashboard also discovers local additions in the configured data root. A versioned file takes precedence over the same relative path in local data. Local copies are left untouched. Each file stem must be unique across areas.

Run `python -m KoreUnitTest.run_suite` for the CI checks. The runner discovers versioned files, supplies temporary suite data paths per file, and fails on an empty suite, import errors or zero tests. It leaves the dashboard build history unchanged. Locally added tests retain their configured data paths when run from the dashboard.

## Architecture

| Element | Role |
|---|---|
| `service.py` | Discovers tests, schedules runs per build, stores results, serves the API |
| `run_file.py` | Runs one test file in its own subprocess: sets `KORESTACK_ROOT`, puts the repo root and the test directory on `sys.path`, loads the file by path |
| `results.sqlite3` | Build-keyed results under `datacontrol/koreunittest` |
| `runs/<build>/<id>.jsonl` | Per-test run logs |

Test classes (`unittest`) and plain `test_*` functions are both executed. A failing or erroring file never stops the others.

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/sessions` | Start a run; `{"rerun": true}` re-runs the current build |
| `GET /api/grid` | Tests against builds |
| `GET /api/runs/{id}` | Log of one test run |
| `/status`, `/ui` | Health and browser UI |

## Troubleshooting

| Problem | What to check |
|---|---|
| A test errors on import | It targets code that no longer exists; update or delete the file |
| Tests show pending | Start a run from the UI, or `POST /api/sessions` |
| Test cannot find repo code | Use `Path(os.environ["KORESTACK_ROOT"])` rather than relative paths |
