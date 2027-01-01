# KoreStack (control plane)

KoreStack is the supervisor of the suite. It resolves shared configuration, launches every enabled service, probes their health, and serves the landing page that ties the suite together. The command line is documented in the [root README](../README.md).

## Role in the suite

Every other subsystem is a separate process with its own port. KoreStack is the only thing the operator starts: it builds the start plan from `config/korestack_config.json`, spawns the services, and keeps the shared URL map so the top bar of every UI can link to every other UI.

## Architecture

| Module | Responsibility |
|---|---|
| `main.py` | Argument parsing, service specs (name, command, port, health URL), start, status, dry-run |
| `dashboard.py` | Landing-page server: `/api/services`, suite URL map (`build_suite_urls`), Ollama endpoints |
| `ollama_control.py` | Talks to Ollama: version, loaded and configured models, System One model and stats |
| `endpoint_explorer.py` | Browser explorer of the HTTP endpoints exposed by the services |

UI assets are in `KoreUI/KoreStack/` and are served live, so there is no build step.

## Landing page

- **Paths**: suite root, data root, and the datacontrol and datauser folders in use
- **KoreDirect** opens a two-pane prompt tester at `http://127.0.0.1:29621/ui`. Each run calls KoreLLM once with no chat history.
- **KoreLLM**: provider, selected models, queue and daily activity. Open **Activity & models** for the timeline and provider controls.
- **Services**: one card per service with health, port, and a link to its UI

KoreLLM is the inference service, separate from Ollama process management. The supervisor launches `KoreLLM/main.py` before KoreAgent2 and publishes the `korellm` UI address (default `http://127.0.0.1:29619/ui`) in `KORE_SUITE_URLS` and `/suite-urls`. The endpoint explorer reads its `/__endpoint_manifest`.

KoreAgent2 runs independently of KoreAgent. Select `--services koreagent2` or use its dashboard controls. The supervisor runs `KoreAgent2/main.py` with `KOREAGENT2_HOST`, `KOREAGENT2_PORT` and `KOREAGENT2_DATA_DIR` (default `datacontrol/koreagent2` under the data root). Its UI defaults to `http://127.0.0.1:29622/` and readiness is checked at `/health/ready`.

The supervisor resolves its selected service registry at startup. Restart KoreStack
after changing the service registry; refreshing the browser alone cannot add a new
service card. Disabled or unselected services do not receive dashboard cards.

## Health contract

Services expose `/health/live` for process liveness and `/health/ready` for readiness. Readiness reports `ready`, `degraded`, `starting`, or `unready`; `starting` and `unready` return HTTP 503, while a degraded service remains reachable and reports its dependency details. The supervisor consumes this readiness endpoint and keeps plain reachability distinct from readiness when a legacy or unknown response is encountered. Each service spec declares its health URL, and the dashboard uses that URL rather than deriving one.

## Configuration

Ports, hosts, and enablement come from `config/korestack_config.json` (`services.<name>`), resolved through `KoreCommon/suite_paths.py`. KoreAgent2 defaults to `network.host` (`127.0.0.1`). Change it only when intentionally exposing the suite on another interface; `0.0.0.0` listens on all interfaces. When running KoreAgent2 directly, use `--agenthost` to select its bind address.

Legacy KoreAgent is archived in `_KoreAgent/`. It cannot be launched by KoreStack, even with an older configuration that enables it.

## Troubleshooting

| Problem | What to check |
|---|---|
| Startup exits before launching children | Run with `--dry-run` to inspect the plan |
| Health stays red | The service port is wrong or the child exited; check its log |
| Dashboard unreachable | `services.korestack.port` (29600) is busy |
| KoreLLM panel is unavailable | Check the KoreLLM service and its configured suite URL |
