# config

Checked-in configuration for the suite. Services read it through `KoreCommon`; nothing here is started by hand.

| File | Purpose |
|---|---|
| `korestack_config.json` | Authoritative suite config: `paths` (including `dataroot`), `services.<name>` host, port and enablement, and MCP endpoints |
| `koreagent_config.json` | Agent context window and optional temperature and seed settings |
| `korellm_config.json` | First-start provider URL and model selections. Once initialised, change them in KoreLLM rather than editing this file. |
| `koreliveweb_config.json` | KoreLiveWeb search provider selection, provider settings, and optional API key |

## Ports

| Port | Service | Port | Service |
|---|---|---|---|
| 29600 | korestack | 29610 | koredocs |
| 29601 | koreagent (legacy, disabled) | 29611 | korecode |
| 29602 | korechat | 29612 | korescrape |
| 29603 | koredatagateway | 29613 | koreliveweb |
| 29604 | korefeed | 29615 | korecron |
| 29605 | korelibrary | 29616 | koretest2 |
| 29606 | korerag | 29617 | koreagentnetwork |
| 29607 | korereference | 29618 | koreunittest |
| 29608 | koregraph | 29619 | korellm |
| 29609 | korecomms | 29620 | koretex |
| | | 29621 | koredirect |
| | | 29622 | koreagent2 |

`network.host` defaults to `127.0.0.1`. KoreAgent2 uses it as its default bind address,
keeping its privileged UI and API on loopback by default. Change it only when
you intentionally want KoreAgent2 reachable on another interface; `0.0.0.0`
binds all interfaces. When starting KoreAgent2 directly, `--agenthost` overrides
the loopback default.

## Data root

`paths.dataroot` holds `datacontrol/` (service state, test cases) and `datauser/` (user files). Override with `KORE_SUITE_DATAROOT` or `KORE_SUITE_DATACONTROL`. Set `paths.backupdir` to an absolute external directory for manual datacontrol snapshots, or use `KORE_SUITE_BACKUP`. User files under `datauser/` are not included in those snapshots.
