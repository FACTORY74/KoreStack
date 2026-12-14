# KoreAgent

KoreAgent is the agent runtime of the suite. It runs the LLM tool-calling loop, owns skills and slash commands, serves the chat UI, and exposes the LLM and System One decision models to every other subsystem.

## Persistent tasks

Planning selects a strategy. Direct work proceeds straight to execution; monitoring checks
once per interval. Batch tasks save a stable ID queue and checkpoint up to ten successful
Working Data references per cycle. Unfinished IDs remain queued across restarts.
Only research and investigation use the multi-branch exploration process described below.

Within a tool session, repeated requests can be skipped for three rounds. The agent
still receives a result for each request, and a state-changing tool clears prior
reads. Full-text collection reads use up to four workers and retain input order.

Open **Persistent tasks** in the agent application bar (`/tasks`). Enter an objective and completion criteria, or select **Start ten-file test** for a deterministic demonstration without an LLM. Select a task to open its live inspector at `/tasks/{id}`.

For a recovery check, wait for **Verified 03.txt**, restart KoreStack, then open the task page again. Look for **Recovered** followed by **Verified 04.txt**. The first file is created when the queue is available. Later steps wait 30 seconds by default. The inspector shows the output directory under `datauser/PersistenceTest/{id}`. Expect ten numbered files and `summary.txt` at completion.

KoreAgent saves checkpoints and activity in `datacontrol/koreagent/persistent_tasks.sqlite3`. A local worker submits one due step when the execution queue is idle. Agent tasks without a saved organization require a planning-only checkpoint that states the deliverable, acceptance checks, relevant tools, tool strategy and Working Data strategy. The organization also creates two or three materially distinct exploration approaches with hypotheses, methods and success measures. The worker tests them sequentially in branch-specific conversations and Working Data scopes, with an eight-tool-round cap per branch, then records evidence and compares all results before ordinary execution. The persisted plan records dependencies, required tools and intermediate work products; execution proceeds one ready step at a time. Each task also persists plan revisions, exploration outcomes, the selected approach, distinct alternatives with a selection rationale, bounded evidence references, attempt outcomes and lessons, and reviewer feedback. Normal agent work sessions can use up to 25 tool rounds; new tasks default to a five-second gap between sessions, a 24-hour/500-cycle overall budget, and a cumulative two-million model-token budget. Token use is based on model-reported prompt and completion tokens and can exceed the limit during the final work session. Existing tasks retain their stored limits; legacy tasks without a token budget remain uncapped, including after reopening. The next session receives this state and is instructed to use new evidence to replan and continue until the criteria are verified or the user must decide. Exploration sessions isolate conversation and Working Data context; they still use the configured chat model and do not run in parallel. This is a persistent orchestration built around the configured chat model, not OpenAI's GPT-6.3 persistent-mode API. Final-file instructions require drafting and validation before replacing an existing deliverable. Failed or malformed agent responses preserve the last checkpoint and receive up to three automatic recovery cycles; repeated failures then require review because tool side effects may already have occurred. Empty final model responses fall back to completed tool results, which are kept in the task conversation for recovery. Agent completion requires explicit criteria evidence, no unmet criteria, a plan with no unfinished steps, and acceptance by a separate no-tools review call using the configured chat model. That review is a distinct pass, not an independent model or objective verifier; inspect results where objective verification matters. Timed-out work is persisted as blocked, cancellation is requested, and resuming requires instructions confirming the log and side-effect review because non-cooperative work may continue in the background. Task creation snapshots the original objective, criteria, task kind, interval, cycle/time limits and token budget in `initial_state`. The **Re-try from start** action archives the current run, restores that snapshot, resets run progress and starts a fresh conversation; optional instructions can be added for the new run. Generated output files are preserved, and archived run summaries, setup and exploration evidence remain available for comparison. Older tasks without a snapshot use their current setup as the baseline on the first retry.

Pause and cancel apply between steps. Elapsed time includes downtime and is checked before starting a step. Preflight dependency failures retry after 30, 60 and 120 seconds within the cycle budget. Interrupted agent turns and repeated checkpoints still require review before resuming. Check the conversation and any side effects, then add instructions and choose **Resume**. The demonstration can reconcile an existing numbered file automatically.

Automatic recovery checkpoints retain the last valid summary instead of recursively wrapping prior failures. Schema errors now include field paths and received-value types, and recovery cycles use a 12-round cap (normal cycles remain capped at 25). The agent prompt lists the exact plan-status enum and evidence-reference object shape, requires string completion evidence, and forbids inventing dataset contents from metadata alone. Tasks can be deleted from the inspector or task list; deletion removes the task and activity history but leaves generated output files intact, and is refused while the task is queued or executing.

## Role in the suite

- **KoreChat** stores the durable threads; KoreAgent reasons and acts on them.
- **KoreComms** messages reach it through KoreChat events.
- **KoreTest2** (prompt tests and the `judge` assert) and **KoreAgentNetwork** (LLM and Decision blocks) call `POST /api/work-packet`.
- It reaches **KoreData**, **KoreDocs**, **KoreCode**, and **KoreLiveWeb** as tools, over MCP and HTTP.
- KoreStack's Ollama State panel reads the model information it reports.

## Architecture

| Layer | Location (`app/`) | Responsibility |
|---|---|---|
| Input layer | `input_layer/` | HTTP routes: sessions, prompts, history, queue, logs, status, KoreChat proxy, slash commands |
| Orchestration | `agent/orchestration/` | Engine, sessions, context window, history, stop state |
| Tool runtime | `agent/tool_runtime/` | Tool loop, guards, recovery, formatting, tool selection and catalog |
| LLM clients | `llm_client*.py` | Ollama, OpenAI-compatible and LM Studio chat; `llm_client_system_one.py` for System One |
| Skills | `system_skills/`, `skill_manager.py` | Built-in skills (`skill.md` plus a Python module), service skill manifests, the skills catalog |
| Context | `context_compactor.py`, `context_manager.py` | Compaction for long conversations |
| Scheduler | `scheduler/` | Background and scheduled prompt execution |
| Datasets | `datasets_pkg/`, `working_data.py` | Record-shaped working sets for multi-step tasks |

## Two kinds of model

- **Chat model**: the normal tool-calling model.
- **System One model**: a decision model, not a chat model. It scores named, typed questions (`choice`, `noul`, `score`) over text, JSON, or images through Ollama's `/v1/systemone` endpoint, returning probabilities. The `SystemOne` skill makes it available to the chat model.

Switch models at runtime with slash commands such as `/systemone model <name>`. Defaults come from `config/koreagent_config.json`.

## Key API

| Endpoint | Purpose |
|---|---|
| `POST /api/sessions/{id}/prompt` | Submit a prompt to a session; stream results via `GET /api/runs/{run_id}/stream` |
| `GET /api/sessions/{id}/history` | Session history |
| `POST /api/work-packet` | One-shot LLM or System One decision call using the configured resident local models; per-request model overrides are rejected |
| `GET /api/skills/catalog`, `POST /api/skills/invoke` | Skill discovery and invocation |
| `/api/skill-manager/...` | Register and manage skills and tools |
| `GET /api/status`, `/api/status/ollama`, `/api/version` | Health, Ollama and build information |
| `GET /api/logs...`, `GET /api/queue` | Run logs and the execution queue |
| `/api/kc/...` | Proxy to KoreChat conversations |

`GET /health/ready` (used by the launcher) and `GET /api/status` share the same
current readiness snapshot. Dependency failures mark the service degraded;
recovery clears that flag. Pending dependencies remain starting, while an
explicit service startup failure remains visible until the service restarts.

## Tool model

Local Python skills, system skills, and remote MCP tools share one internal contract. Results stay structured and keep provenance. The runtime enforces guardrails: it corrects or blocks invalid, inactive, or repeated tool calls, requires fetched evidence for web-grounded answers, and prevents false-success claims about actions never performed. Only a narrow selection of tools is exposed per turn.

## Configuration

- `config/koreagent_config.json`: LLM host, chat model, System One model, context window
- `config/korestack_config.json`: MCP connections and service URLs
- Local Ollama auto-start is off; set `KORE_OLLAMA_AUTOSTART=1` to let KoreAgent launch it

## Skill authoring

Add a folder under `app/system_skills/` with a `skill.md` and a Python module. The catalog is rebuilt when skill inputs change.

## Troubleshooting

| Problem | What to check |
|---|---|
| Model calls fail | The LLM host is reachable and the configured model exists |
| System One calls fail with 404 | The Ollama build lacks `/v1/systemone`, or the configured model is not a System One model |
| Tools do not appear | Skill catalog inputs and MCP connections |
| Scheduled work does not run | KoreCron is running and its trigger targets a running service |
| Session history looks inconsistent | KoreChat and KoreAgent share the same data root |
