# KoreStack

KoreStack is a local-first AI workspace built from cooperating Python services: an agent runtime, a conversation store, a data layer, document and code editors, an external communications hub, visual agent networks, scheduling, and two test subsystems. It is started, supervised, and used as **one system**; you never launch a subsystem on its own.

![KoreStack animated screenshots](korestack_screenshots_2026-08-17.gif)

## Quick start

Requirements: Python 3.15 or newer, a writable data root, and an Ollama host (or other configured LLM endpoint). Windows, macOS, and Linux are supported. CI tests Python 3.15 and the latest stable Python 3 release on all three platforms.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --require-hashes -r requirements.txt
python .\main.py
```

On macOS or Linux, create and activate the environment with:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r requirements.txt
python main.py
```

Then open the landing page at `http://127.0.0.1:29600/`. It lists every service with its health, and links to each subsystem UI.

Before the first run review `config/korestack_config.json` (ports, `paths.dataroot`) and `config/korellm_config.json` (provider URL and models). See [config/README.md](config/README.md).

## Command line

This is the only place the suite's command line is documented. The root `main.py` runs `KoreStack/main.py`.

| Command | Effect |
|---|---|
| `python .\main.py` | Start every enabled service plus the landing page (same as `start`) |
| `python .\main.py status` | Report the health of the running services |
| `python .\main.py --dry-run` | Print the resolved start plan without launching anything |
| `python .\main.py --services a,b` | Start only the named services (`all` by default) |
| `python .\main.py --host H --ui-port P` | Override the bind host and landing-page port |
| `python .\main.py --open-browser` | Open the landing page once started |

Default service names: `korechat`, `korellm`, `koredirect`, `koreagent2`, `koredatagateway`, `koredocs`, `korecode`, `korecomms`, `koreliveweb`, `korecron`, `koretest2`, `koreunittest`, `koreagentnetwork`.

For a partial stack with agent inference, select `--services korechat,korellm,koreagent2`. KoreStack launches KoreChat and KoreLLM before KoreAgent2. The original KoreAgent is disabled and excluded from bulk startup.

## The subsystems

| Subsystem | Port | What it does | How it contributes |
|---|---|---|---|
| [KoreStack](KoreStack/README.md) | 29600 | Supervisor and landing page | Starts, probes, and links every other service; shows Ollama state |
| [KoreAgent2](KoreAgent2/README.md) | 29622 | Agent runtime: sessions, decision-driven tool loop, skills and slash commands | Coordinates agent work and tools |
| [KoreDirect](KoreDirect/README.md) | 29621 | Stateless prompt testing | Send one input to the configured LLM or decision model |
| [KoreLLM](KoreLLM/) | 29619 | Shared model inference and activity | Routes inference requests to model providers |
| [KoreChat](KoreChat/README.md) | 29602 | Canonical conversation, message, and event store | Shared thread record for the agent and the comms layer |
| [KoreData](KoreData/README.md) | 29603 + children | Gateway over feed, library, RAG, reference, graph, and scrape services | One search and retrieval surface for agents and browsers |
| [KoreDocs](KoreDocs/README.md) | 29610 | Documents, spreadsheets, and diagrams on the user filesystem | Agent-editable user content, via UI and MCP |
| [KoreCode](KoreCode/README.md) | 29611 | Browser code workspace with indexing and AI edit flows | Coding surface scoped to the repository |
| [KoreComms](KoreComms/README.md) | 29609 | Discord, Gmail, SFTP, and manual message bridges | Isolates external channels from the agent |
| [KoreLiveWeb](KoreLiveWeb/README.md) | 29613 | Web search, fetch, navigation, and Wikipedia MCP tools | Live web evidence, kept apart from local data |
| [KoreCron](KoreCron/README.md) | 29615 | Scheduled triggers | Time-based starter for tests and named networks |
| [KoreTest2](KoreTest2/README.md) | 29616 | System tests: prompts and commands run against the live interfaces | Per-build regression of the whole stack |
| [KoreUnitTest](KoreUnitTest/README.md) | 29618 | Python unit tests, one file per test | Per-build regression of internal code |
| [KoreAgentNetwork](KoreAgentNetwork/README.md) | 29617 | Visual, executable networks of Python, LLM, Decision and Agent2 blocks | Composable automation that calls other services |

Shared support:

| Folder | Role |
|---|---|
| [KoreFile/](KoreFile/README.md) | Shared user files, document history and workspace paths rooted at datauser |
| [KoreCommon/](KoreCommon/README.md) | Path, config, logging, and service helpers imported by every service |
| [KoreUI/](KoreUI/README.md) | Service-specific templates and static assets; [UIElements](KoreUI/UIElements/README.md) is the shared shell and top bar |
| [config/](config/README.md) | Checked-in suite configuration |

## Architecture

```text
                     KoreStack (29600) supervisor + landing page
                                   | starts / probes /health/ready
   +-----------+-----------+-------+-------+-----------+------------+
 KoreChat   KoreAgent2   KoreData     KoreDocs/Code   KoreComms   KoreLiveWeb
 threads    orchestration gateway     user content    channels    web tools
     ^         ^   ^         ^
     |         |   +---------+---- MCP tools, skills
     |         |
 KoreCron -> KoreAgentNetwork runs  KoreAgentNetwork -> /api/inference
 KoreCron -> Test/UnitTest sessions KoreTest2 judge  -> /api/inference
                                    KoreUnitTest     -> runs repo test files
```

- **Control plane**: KoreStack resolves config, launches services, and polls each `/health/ready`.
- **Agent runtime**: KoreAgent2 owns orchestration and tools. KoreChat owns durable conversation state. KoreComms owns external channels.
- **Data services**: KoreData and KoreDocs stay domain services that the agent reaches through MCP and HTTP, never internal libraries.
- **LLM models**: KoreLLM serves `POST /api/inference` and exposes activity and configuration at `/api/activity` and `/api/config`. KoreDirect calls KoreLLM directly for single-turn prompt testing.
- **Automation and testing**: KoreCron triggers time-based work; KoreAgentNetwork builds visual pipelines; KoreTest2 and KoreUnitTest verify each new build.

### Shared service contract

- `/` or `/ui`: browser shell
- `/api/...`: JSON API
- `/status`: service status; `/health/ready`: readiness probe used by KoreStack
- `/mcp`: MCP tools, where a service exposes them

Browser pages share the `KoreUI/UIElements` shell and top bar, which links all suite UIs.

## Data layout

| Location | Purpose |
|---|---|
| `<dataroot>/datacontrol/` | Service-owned state: databases, schedules, logs, test cases and results |
| `<dataroot>/datauser/` | User content: documents, sheets, diagrams, files that networks and agents read and write |

`<dataroot>` is `paths.dataroot` in `config/korestack_config.json`, overridden by `KORE_SUITE_DATAROOT`. The repo `Data/` folder is a reference layout only.

KoreStack's manual backup utility snapshots only `datacontrol`; user-owned
`datauser` content must be backed up externally. See
[Backup and Recovery](docs/BackupRecovery.md) for setup and tested restore steps.

## Troubleshooting

| Problem | What to check |
|---|---|
| Start fails immediately | Activate the venv and rerun `pip install -r requirements.txt` |
| A service is red on the landing page | `python .\main.py --dry-run` for ports and enablement, then that service's log in `<dataroot>/datacontrol/logs` |
| Missing folders or databases | `paths.dataroot` must point to a writable location |
| Model calls fail | Check KoreLLM availability, provider settings and selected models |
| Unstyled pages | `KoreUI/UIElements/` must be present |
| One service blocks the rest | Start fewer with `--services ...` |

## Documentation rule

Primary documentation lives in the root and subsystem READMEs. [ChangeLog.md](ChangeLog.md) records dated changes.

Project-wide intent and architecture are defined in [Requirements.md](docs/Requirements.md)
and [Design.md](docs/Design.md). Architectural changes that alter a documented trust
boundary, service contract, persistent data format, or model policy require an ADR
under `docs/adr/`.
