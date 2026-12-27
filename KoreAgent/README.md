# KoreAgent

KoreAgent runs the tool-calling loop, owns skills and slash commands, and serves the chat UI. It sends all model requests to [KoreLLM](../KoreLLM/README.md).

## How KoreAgent handles a prompt

This is the path for **one message in an interactive chat**. [Persistent tasks](#persistent-tasks) have their own controller. A [work packet](#key-api) is a one-shot model request, not this workflow.

```text
1. Route prompt ---- slash command --> Handle command and return
       |
       v
2. Restore conversation from KoreChat
       |
       v
3. Interpret request ---- direct answer --> Go to step 8
       |
       v
4. Prepare tools and context, with or without a plan
       |
       v
5. Choose next action <----------------------------------+
       |                                                 |
       +-- Tool calls --> 6. Record results or errors ---+
       |                                                 |
       `-- Draft -------> 7. Review ---- correction -----+
                                |
                                v
                         8. Save and display reply or failure
```

### 1. Route the message

The [session endpoint](app/input_layer/routes_sessions.py) validates the session and prompt, assigns a run ID and opens an event stream for the UI.

- `/stoprun` signals a stop immediately. Other slash commands go to the command handler rather than the ordinary chat loop.
- For ordinary text, the endpoint stores an inbound message in KoreChat and watches for the reply. **The HTTP request handler does not call the model.**

### 2. Restore the conversation

The [KoreChat event worker](app/input_layer/koreconv_input.py) picks up a `response_needed` event, finds the inbound message and loads the conversation history, any compacted summary and saved Working Data. It checks whether the message has already been answered. The [orchestration engine](app/agent/orchestration/engine.py) starts the run log and builds the catalogue of tools available for this request.

### 3. Decide whether to answer or do work

The [planner](app/agent/orchestration/planning.py) makes a **no-tools call to the configured chat model**. It supplies the request, recent history, summary, Working Data inventory and available capabilities. The model returns a structured decision. KoreAgent validates it before proceeding.

| Decision | What happens next |
| --- | --- |
| **Direct** | For a simple conversational reply, the decision contains the answer. A valid direct answer skips steps 4-7 and goes to step 8. |
| **Execute** | The model proposes an objective, initial tools, approach, constraints and completion criteria. It can flag requirements such as using a tool, citing sources or returning an exact word count. |
| **Planning fails** | If the call fails or the decision is invalid, the engine logs the reason and continues with ordinary tool discovery **without a plan**. The original request remains, but plan-specific checks may be absent. |

An otherwise valid execution plan with an empty checklist uses the original request as its completion criterion. This exception does not apply to immediate publication.

### 4. Prepare the first working round

KoreAgent combines system tools, saved selections and the planner's suggested tools within the available tool slots. It assembles the system instructions, any historical summary, conversation history, provisional plan and finally the current request.

**The plan is advice, not a script or a permission list.** The model can change approach and discover other skills. KoreAgent does not run each proposed step automatically or require a progress check after each step.

### 5. Choose and execute the next action

The [tool loop](app/agent/tool_runtime/loop.py) repeats until the model proposes an answer, the run stops, a call fails or the round budget runs out:

1. **KoreAgent** refreshes the active tools, checks for a stop request and [sizes the context window](app/agent/orchestration/context_window.py) for this call. The configured context is a ceiling, not the allocation for every call.
2. **The chat model** returns one or more native tool calls, or text for a draft answer. Printing a tool name in prose does not execute it.
3. **KoreAgent** checks the calls and dispatches permitted operations through the [skill executor](app/skill_executor.py). A tool may read data or change state. A later failed review does not undo a completed action.
4. **KoreAgent** adds results, errors or recovery instructions to the conversation. The model sees these on the next round and chooses what to do next. A draft moves to step 7.

### 6. Track evidence and handle failed reads

This happens **during** the loop, not as a separate research phase. Working Data holds named values and collections of records. A search can return a collection name and a preview rather than every document. The model must request the underlying text if the preview does not establish the answer.

For example, for *"List the active RAF aircraft models and the number of units of each"*, finding an article titled *Royal Air Force* is a search result. Reading a dated inventory that ties each model to a quantity is evidence. The model decides whether to follow a link, inspect a collection, try a different source or report a gap. The runtime does not automatically fill a table of missing quantities.

The [retrieval tracker](app/agent/tool_runtime/retrieval.py) can skip duplicate requests and retire repeatedly failing methods for the run. This limits retries but does not guarantee that a different query advances the task.

### 7. Draft, check and correct

KoreAgent can request a draft before the round limit to leave room for corrections. On the last round, if tools have returned results, it asks for an answer without offering more tools.

- **Runtime checks** include whether a required tool was called, exact word count, JSON parsing, source links and confirmation of required scheduled publication, where applicable.
- **Model review** is a separate no-tools call to the **same chat model**, not System One. It compares the draft with the original request, plan and bounded excerpts of up to the last 20 tool results. It does not independently retrieve or verify the sources.
- **Correction** sends the draft and identified gaps back to the loop if budget remains. An unresolved review failure produces a failure response rather than streaming the unverified draft as a successful answer.

The reviewer can accept an honest explanation of missing evidence. **A successful run does not necessarily mean every requested fact was found.**

### 8. Save and display the outcome

The event worker retries the orchestration once for empty or placeholder-token output, not for every unsuccessful answer. It writes the outbound reply and run metadata to KoreChat, updates conversation state and saved Working Data, and can queue compaction for a long conversation. Raw tool-output turns are not replayed as permanent chat history. The session endpoint observes the stored reply and reports it to the UI.

Each reply shows the available input and output token totals, generation speed (`tok/s`) and elapsed time underneath it. The same footer appears when reopening a conversation. Older replies without recorded telemetry show `Metrics unavailable`.

### How to trace a run

Read the run log in this order. A **round** is one pass through the working loop, not one tool operation or one KoreLLM call. Planning and review add model calls outside the round count.

| Log marker | Question to ask |
| --- | --- |
| `ORCHESTRATION RUN` | What request, model, context ceiling and round limit did the engine receive? |
| `[task interpretation]` | Did it understand the goal and preserve the constraints? Did it fall back to discovery? |
| `TOOL ROUND` and `KoreLLM call` | What did the model choose next? Did inference finish, and what new evidence did the round add? |
| `[completion review]` | What was missing from the draft? Was there a subsequent correction or did the run end? |
| `TOOL CALL SUMMARY` | Which actions actually ran, what did they return, and did any change state? |
| `CONTEXT MAP` and `WORKING DATA STATE` | What was in the model's conversation, and what was stored separately for retrieval? |

Direct replies and early failures can skip later markers. A completed KoreLLM call means that inference finished, not that the user's task succeeded.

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
| Inference client | [korellm_client.py](app/korellm_client.py) | KoreLLM requests, streaming, status, job attribution and call logs |
| Skills | `system_skills/`, `skill_manager.py` | Built-in skills (`skill.md` plus a Python module), service skill manifests, the skills catalog |
| Context | `context_compactor.py`, `context_manager.py` | Compaction for long conversations |
| Scheduler | `scheduler/` | Background and scheduled prompt execution |
| Datasets | `datasets_pkg/`, `working_data.py` | Record-shaped working sets for multi-step tasks |

## How KoreAgent uses KoreLLM

```text
Chat, skills, work packets and background workers
    -> korellm_client.py -> KoreLLM -> configured provider
```

KoreAgent decides **what to ask**: messages, tools, response schema, context size, sampling and job priority. KoreLLM decides **how to run it**: provider, model selection, queueing, residency, generation limits and provider-specific error handling. The provider URL reported in status is for display and suite management, not an inference destination for KoreAgent.

| Operation | Used for |
| --- | --- |
| Chat | Task interpretation, tool rounds, review, conversation compaction and workspace calls |
| Generate | Text generation for optional model-assisted skill summaries and diagnostics |
| Decision | Typed System One questions, with optional images |
| Status | Read configuration and available or resident models without loading or unloading them |

- **Chat model**: the normal tool-calling model.
- **System One model**: a decision model, not a chat model. It scores named, typed questions (`choice`, `noul`, `score`) over text, JSON, or images. The `SystemOne` skill makes it available to the chat model when the provider supports decisions.

KoreAgent reads model settings from KoreLLM at startup and on health checks. Startup, reload and shutdown never preload or unload models. Use **KoreLLM → Provider & models** to configure the provider, select chat and decision models, or manage residency. Agent slash commands cannot change these settings.

Chat and generation inherit KoreLLM's output-token and generation-time limits. A request can specify a lower limit, for example for a background workspace step.

Interactive jobs use priority 1, stateless work packets priority 2 and persistent jobs priority 4. These priorities apply at KoreLLM. Stateful agent turns still run serially; a work packet can run while a turn is waiting.

The interactive inference path sets `include_log: true`. KoreAgent appends KoreLLM's formatted `call_log` once to the current run log (the service session outside a run), including streamed and failed calls. The client removes the report before returning results or raising errors. Round and tool notes remain local.

## Key API

| Endpoint | Purpose |
|---|---|
| `POST /api/sessions/{id}/prompt` | Submit a prompt to a session; stream results via `GET /api/runs/{run_id}/stream` |
| `GET /api/sessions/{id}/history` | Session history |
| `POST /api/work-packet` | One-shot chat or System One decision call via KoreLLM; per-request model overrides are rejected |
| `GET /api/skills/catalog`, `POST /api/skills/invoke` | Skill discovery and invocation |
| `/api/skill-manager/...` | Register and manage skills and tools |
| `GET /api/status`, `/api/status/llm`, `/api/version` | Health, model status and build information. `/api/status/ollama` remains a compatibility alias. |
| `GET /api/logs...`, `GET /api/queue` | Run logs and the execution queue |
| `/api/kc/...` | Proxy to KoreChat conversations |

`GET /health/ready` (used by the launcher) and `GET /api/status` share the same
current readiness snapshot. Dependency failures mark the service degraded;
recovery clears that flag. Pending dependencies remain starting, while an
explicit service startup failure remains visible until the service restarts.

## Tool model

- **Discovery:** The [tool catalogue](app/sessions/tool_catalog.py) distinguishes known tools from those offered in the current round. The model can search for skills and activate them during a run. See [the prompt workflow](#how-koreagent-handles-a-prompt).
- **Web access:** When only web navigation is available, planning and skill discovery identify that limit. A page read returning HTTP 429 pauses page requests to that host for the rest of the run, not other sources.
- **Python execution:** Off by default. Start a request with `Run Python:` or `Execute this code:` followed by the task or snippet to allow it for that request only. Research, arithmetic, code review, previous turns and sandbox settings do not grant permission.

## Configuration

- [koreagent_config.json](../config/koreagent_config.json): context window and sampling settings.
- [korestack_config.json](../config/korestack_config.json): MCP connections and service URLs, including the required `korellm` service.
- [korellm_config.json](../config/korellm_config.json): first-start provider and model defaults. Existing KoreLLM installations keep their saved settings.

**Migration:** Start KoreLLM before KoreAgent. Remove `KOREAGENT_STANDALONE` and any provider host, model or `--max-predict` arguments from custom launch scripts. Use `--ctx`, `--agenthost` and `--agentport` for Agent settings. `--agenthost` is the Agent's own listening address. There is no direct provider fallback. If KoreLLM goes offline, health checks report the dependency failure and continue checking for recovery.

## Skill authoring

Add a folder under `app/system_skills/` with a `skill.md` and a Python module. The catalog is rebuilt when skill inputs change.

## Troubleshooting

| Problem | What to check |
|---|---|
| Model calls fail | Check the KoreLLM service URL, Agent readiness and the call in KoreLLM activity |
| System One calls fail | Check that KoreLLM reports a decision model and the active provider supports decisions |
| Tools do not appear | Skill catalog inputs and MCP connections |
| Scheduled work does not run | KoreCron is running and its trigger targets a running service |
| Session history looks inconsistent | KoreChat and KoreAgent share the same data root |
