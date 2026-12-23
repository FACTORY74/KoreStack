# KoreAgent

KoreAgent is the agent runtime of the suite. It runs the LLM tool-calling loop, owns skills and slash commands, serves the chat UI, and exposes the LLM and System One decision models to every other subsystem.

## Persistent tasks

Open **Persistent tasks** (`/tasks`) or use **Make persistent** in chat. Review the outcome, constraints, acceptance checks and deliverable before starting. Examples include a local news digest, a referenced report, a feed investigation, monitoring and a reversible optimisation. Effort presets set the budgets under Advanced settings. Browser notifications require permission and an open tasks page.

New tasks start useful work immediately. Automatic mode can select a batch; direct, research, investigation, monitor and optimisation modes guide the worker without requiring a separate planning turn. Older saved runs keep their original checkpoint protocol on resume. **Re-try from start** archives the run, restores the saved setup and uses the new worker in a fresh conversation. It does not delete output files.

The local worker submits one due step when the shared queue is idle. Each worker turn receives a short brief, recent operation evidence, relevant Working Data names and the last result rather than the full conversation. A routine response can be `{"status":"continue","completed":"Saved the draft","next":"Check citations"}`. Blocked responses ask a specific question. Completion requires evidence, no unfinished work and a separate no-tools review using the configured model. The reviewer is not a second independent model.

### Long-running workspace

Choose **Long-running workspace** in [Persistent tasks](http://127.0.0.1:29601/tasks). Try **Plan a long investigation** for an example that uses only the brief. Optionally supply a datauser-relative file or folder. Workspace mode needs KoreLLM. It runs separately from the interactive Agent queue and has no general-purpose tools, web access or external delivery. Use the regular modes for tasks that need those capabilities.

The controller snapshots UTF-8 input files up to 128 MiB in total. Folder scans include TXT, Markdown, JSON, JSONL, CSV and HTML. Top-level JSON arrays and JSONL provide individual records. Other text is divided into 4,800-character passages, so CSV rows and HTML elements can cross boundaries. Keep generated outputs outside the source folder.

- The model selects exact passages. The controller verifies them against source text and grows short batches from one to four after successful calls. Missing or incorrect passages go back individually.
- Groups of up to four results feed into successive comparisons. The model can propose two to four smaller questions per assignment, up to four levels and 100 additional questions per run. It can request an exact phrase search across the local collection for up to two more source records. Each result records the inputs and versions used.
- An oversized intermediate answer is saved as a draft. For a top-level problem the next call requests a structured plan of smaller questions. Child assignments and joins condense their draft instead of automatically growing the tree. Resume an older task blocked on the 1,600-character limit to apply this recovery path.
- The final edition is a concise document of up to 6,000 characters, with a separate JSON index of accepted work. A fresh call to the same model checks the draft and can reopen an input. These checks do not guarantee factual accuracy. Workspace writes only inside `datauser/PersistentTasks/<task ID>/run-<number>/`, regardless of filenames in the brief.
- Set the cycle allowance for the collection. A conservative starting estimate for straightforward inputs is one call per passage, about one comparison per three passages and extra calls for review, retries and new questions. The default is 500 calls. Workspace creation allows up to 100,000 cycles and 100 million tokens. Limits are checked between calls. Partial indexes are saved every 250 cycles when processing intermediate work and on a budget stop or blocker.
- Use the workspace filter to inspect results, dependencies or blocked items. Pause before reopening a branch or checking for source changes. Changed records invalidate their dependants. Added or removed records require a new run. Resume to continue. New instructions guide subsequent work. Reopen earlier results explicitly if the new instruction changes their validity.

SQLite holds the original input, drafts, results and staged model responses. A restart revalidates a staged answer without another call. A call interrupted before its response was recorded may have to run again. Keep the task database private. Deleting a task removes its workspace records and leaves its files in place.

### Structured workspace investigations

Under **Long-running workspace → Reasoning**, choose **Design an experiment** for a proposed test or **Investigate evidence** for an assessment of available records. Automatic applies these strategies to investigation and experiment briefs with a Markdown-compatible output. **Standard workspace** retains the original execution path. Existing saved runs keep their graph. Starting a new run rebuilds it from the saved brief.

The controller saves the intent and acceptance criteria before the first inference. It preserves explicitly listed topics in requests like “Consider retrieval, grouping, selection and reporting separately”. Otherwise the planner proposes two to six topics. Each branch gets the common subject, its own topic and its immediate inputs. Cross-topic comparison happens after individual reviews.

| Work item | Stored result |
| --- | --- |
| Hypothesis | One proposed explanation and the assumption it depends on |
| Outcome check | A hypothetical input and output that test whether the explanation causes the requested effect, its opposite or an unrelated change |
| Evidence request | Records needed to distinguish the explanation and search terms |
| Local retrieval | Up to three matching passages, with record IDs, versions and offsets |
| Assessment | Exact quoted passage and a separate interpretation, or an explicit unknown |
| Test design | Procedure, control, measurement, prediction and an observation that would refute it |
| Challenge | A scoped review that can return a deficient step for repair |
| Final comparison | Ordered tests, rationale and a review against the original checks |

Attach local data when the question concerns an existing implementation. With no inputs, the controller records missing evidence without an inference call. A saved network attachment supplies its run summary only. Retrieval never follows arbitrary paths or links. A verified quote establishes what the source says. The model still has to judge relevance and accuracy.

The controller renders the reviewed sections into a Markdown document. The 6,000-character limit for a standard workspace draft does not apply to the assembled investigation. Each section is reviewed with its procedure and evidence. The final reviewer receives a compact summary, the comparison and the original checks. A failed check can reopen a single step and its dependants. Unrelated sections keep their versions. Each reviewer has two automatic revisions per topic before intervention. The results index includes the fixed checks and structured records.

The workspace shows reviewed sections, source-backed assessments, unknowns and corrections. Rates use all reported tokens for the run. A resolved review counts a distinct reviewer that requested revision and subsequently accepted a result. These are process measurements, not independent evidence of quality.

#### Comparing orchestration and model size

Use a JSON file containing `objective`, `criteria` and optionally `source_path` relative to datauser. The paired benchmark takes one input snapshot and uses separate output directories and databases. It submits real, opportunistic calls to the current KoreLLM model. The default allowance per strategy is 60 calls, 50,000 tokens and 30 minutes elapsed, including deferrals. Use a new output directory each time.

```powershell
.\.venv\Scripts\python.exe KoreAgent/benchmark_workspace.py brief.json run-small --strategy proposal
.\.venv\Scripts\python.exe KoreAgent/benchmark_workspace.py brief.json run-large --strategy proposal --reverse
```

For the second pair use a different configured model. The benchmark never switches the suite model itself. Compare the saved conditions and source hashes before scoring the anonymised editions against the same held-out criteria. Check unsupported claims, whether tests distinguish alternative causes, coverage, time and total tokens. A single pair measures variation between strategies on one model. Estimating a model-size effect requires both models and repeated trials.

### Checkpoints and recovery

KoreAgent stores task state, events, tool intents, results and Working Data snapshots in `datacontrol/koreagent/persistent_tasks.sqlite3`. Confirmed file writes are checked against the actual bytes. A malformed worker summary does not erase those writes. The inspector shows recorded operations and can preview verified UTF-8 text files up to 1 MiB as plain text. Delete removes task records, not generated files.

Batch work uses stable source IDs, up to ten pending IDs per turn. Save each finished result in the assigned Working Data slot (`item_000001`, etc.) or in `datauser/PersistentTasks/{task_id}/run-{run_number}/item_000001.ext`. Slots are for finished items, not drafts. The controller can reconstruct these references after an interruption or malformed checkpoint. Other explicit batch references must identify nonempty Working Data or a recorded output. The assembled result still needs verification.

For a final file, return `output` with its datauser-relative path. The verifier checks recognised English requirements against actual files, including document and per-article or per-section word counts, links, distinct sources and dates. Use semantic HTML articles, sections or headings. Headings and recognised metadata are excluded from summary counts. Subjective quality, source grounding and unrecognised constraints still require review.

Use **Add instructions** to redirect work between steps. Pause and cancel also take effect between steps. New tasks default to a five-second interval, 500 cycles, 24 active hours and two million reported model tokens. Active time excludes scheduled waits, pauses and waiting for decisions. An optional absolute deadline includes those waits. Limits are enforced between turns, so a final turn can exceed its allowance. Extend budgets without discarding progress; extending does not move an absolute deadline. Pre-existing runs without a mode retain their elapsed-time accounting.

Invalid checkpoints receive a bounded repair attempt and up to three recovery turns. Dependency retries back off for 30, 60 and 120 seconds. Three non-monitor working turns without new successful operations or batch progress require review. Check interrupted or uncertain actions before resuming. Recognised delivery, publication and scheduling tools require a standalone `approve: tool_name` line in the task instructions. Review the exact action first. A missing receipt is not permission to resend.

### Monitoring and networks

In monitor mode, choose an incoming KoreFeed watch or a datauser file. The feed watch saves the initial baseline without calling the model and supplies up to the latest 20 entries on change. A file watch checks initially and then compares the modification time and size. Unchanged polls use neither model tokens nor worker cycles. Without a watch source, the worker checks once per interval. **Run now** forces a check.

Load a KoreAgentNetwork to attach a read-only snapshot of its last saved run (node status, errors and timing, not raw outputs). The editor link selects that network without running it. A completed task can be exported as an editable procedure proposal for review, not an executable network or a schedule.

Within a tool session, repeated requests can be skipped for three rounds. The agent
still receives a result for each request, and a state-changing tool clears prior
reads. Full-text collection reads use up to four workers and retain input order.

### Restart diagnostic

Select **Start ten-file test** for a deterministic demonstration without an LLM. Select a task to open its live inspector at `/tasks/{id}`.

For a recovery check, wait for **Verified 03.txt**, restart KoreStack, then open the task page again. Look for **Recovered** followed by **Verified 04.txt**. The first file is created when the queue is available. Later steps wait 30 seconds by default. The inspector shows the output directory under `datauser/PersistenceTest/{id}`. Expect ten numbered files and `summary.txt` at completion.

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
| LLM clients | `llm_hub.py`, `llm_client*.py` | KoreLLM inference, model discovery and control; standalone Ollama compatibility |
| Skills | `system_skills/`, `skill_manager.py` | Built-in skills (`skill.md` plus a Python module), service skill manifests, the skills catalog |
| Context | `context_compactor.py`, `context_manager.py` | Compaction for long conversations |
| Scheduler | `scheduler/` | Background and scheduled prompt execution |
| Datasets | `datasets_pkg/`, `working_data.py` | Record-shaped working sets for multi-step tasks |

## Two kinds of model

- **Chat model**: the normal tool-calling model.
- **System One model**: a decision model, not a chat model. It scores named, typed questions (`choice`, `noul`, `score`) over text, JSON, or images through Ollama's `/v1/systemone` endpoint, returning probabilities. The `SystemOne` skill makes it available to the chat model.

KoreAgent reads active models from KoreLLM at startup and on health checks. Hosted startup, reload and shutdown never preload or unload models. Use **KoreLLM → Provider & models** to configure the provider, select chat and decision models, or manage residency. Agent slash commands cannot change these settings.

Hosted chat and generation inherit KoreLLM's output-token and generation-time limits. An explicit shorter call timeout still applies. `--max-predict` controls standalone inference only.

Interactive jobs use priority 1, stateless work packets priority 2 and persistent jobs priority 4. These priorities apply at KoreLLM. Stateful agent turns still run serially; a work packet can run while a turn is waiting.

Hosted chat, generation and decision requests set `include_log: true`. KoreAgent appends KoreLLM's formatted `call_log` once to the current run log (the service session outside a run), including streamed and failed calls. The adapter retains `call_id` but removes the report before returning results or raising errors. Round and tool notes remain local. Standalone Ollama keeps its own logging.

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

- `config/koreagent_config.json`: context window and sampling settings. Host and model defaults apply only in standalone mode.
- `config/korestack_config.json`: MCP connections and service URLs
- Hosted mode uses the `korellm` suite URL and never falls back to Ollama on errors. Set `KOREAGENT_STANDALONE=1` before launch to use a running Ollama server directly.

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
