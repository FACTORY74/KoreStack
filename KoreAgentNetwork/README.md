# KoreAgentNetwork

KoreAgentNetwork is the visual automation layer. A network is a persisted JSON diagram of blocks joined by named connections; the output ports of one block become the input values of the next. Networks are how a user composes calls to the other subsystems without writing a service.

## Role in the suite

- Blocks reach any configured KoreStack service over HTTP (`api_get`, `api_post`).
- LLM and Decision blocks and Python model helpers use KoreLLM `POST /api/inference`. Each request identifies the network and block. Manual runs use priority 2 and scheduled KoreCron runs use priority 3. Queue waiting (up to 900 seconds) is separate from inference but still counts towards the network and block deadlines.
- Networks live in the user's data space, so they are portable and editable.

## Working in the editor

Select a network by name. Use the arrow keys, Home or End on the sidebar tabs. Select a block title with Enter or Space to inspect it. The adjacent play button runs that block. Protected networks allow inspection and execution. Use the lock beside a network name to change protection.

**Fit** shows all blocks and their connections. Use the minus and plus buttons to zoom around the centre, the percentage button to restore 100%, or Ctrl and the mouse wheel to zoom around the pointer. These controls change only the view.

### Editing and navigating

- **Undo** and **Redo** restore up to 50 definition edits in the current editor. Use Ctrl+Z and Ctrl+Shift+Z or Ctrl+Y outside text fields. On macOS use Command. History resets on reload, network change or protection change. Undo cannot reverse a tool call, file write or email.
- **Find** (Ctrl+K) searches block names, IDs, types, ports and exits. Press Enter to centre the first match. The **Blocks** panel lists the same results.
- **Auto layout** places dependencies in successive columns using both trigger and data links. It saves the new positions and fits the graph. Execution order and code stay unchanged. Undo restores the previous layout.
- **Validate** checks the current definition without running any blocks. **Checks** lists errors and warnings. Select a block-specific finding to inspect it. Errors prevent a full run before previous results are cleared. Checks cover wiring, cycles, Python syntax, prompt placeholders and supported model outputs. Missing Python inputs and possible trigger payloads can produce warnings. Validation cannot predict tool behaviour, service availability or dynamically computed values.
- **Step** and individual play buttons check the selected block with its current input values. **Run network** starts from saved defaults and connections, so use **Use as default** for edits that should apply to a full run.
- **Timeline** shows each invocation on one time scale, including repeated exits, errors and active blocks. Nested calls overlap their parent. The span includes pauses between manual steps. Select a row to inspect that block's latest data. Older results without timestamps use an approximate sequential layout.

## Agent2 integration

The starter network reads `api_get("koreagent2", "/status")`. Agent2 exposes the main and decision model names in the top-level fields `model` and `system_one_model`. Model blocks continue to use the KoreLLM queue directly. Only an explicit **Agent2** block delegates a task to the agent.

Choose **Agent2** and **+ Block**. Connect an upstream output to the `prompt` input. The default template `{prompt}` passes that task directly to Agent2. You can also write a custom template such as "List the files in {folder} and identify the latest report." Connect the folder input or enter a JSON string such as "/reports" in Data and click **Use as default**. Wire the response output to the next block. Additional available ports are prompt, session_id, run_id, completion_tokens and elapsed_ms.

Each invocation creates a fresh session through Agent2's prompt endpoint and reads its event stream. KoreChat retains the conversation. Agent2 can call its enabled tools and make real changes, including on scheduled runs. Slash commands are disabled. A timeout ends the network's wait and the agent may still be working. Check Agent2 before retrying. The network never automatically resubmits a task.

## Block types

| Block | What it does |
|---|---|
| Python | Runs user code with `inputs` and an `outputs` dictionary |
| Agent2 | Delegates a templated task to KoreAgent2 with tool access and returns its reply |
| LLM | Renders a prompt template from the inputs and returns the model response |
| Decision | Asks System One a yes/no question about the inputs; outputs the probability and pass or fail against a threshold |

Each block has a "Label & Type" header, input ports, and output ports. An output may feed several inputs, but an input accepts only one connection; selecting an existing route again removes it. A port set to `NoValue` stops downstream blocks from running.

## Python block helpers

Python blocks may `import` a safe allowlist of stdlib modules (`datetime`, `time`, `collections`, `itertools`, `csv`, `random`, `hashlib`, `base64`, `urllib.parse` and similar); `os`, `sys`, `subprocess`, `pathlib`, `io` and network modules are blocked, and third-party packages cannot be imported. The list is `ALLOWED_IMPORTS` in `app/runtime.py`.

Python file helpers use [KoreFile](../KoreFile/README.md). The working directory and / both refer to the datauser root. For compatibility, list_files returns names relative to that root.

| Helper | Use |
|---|---|
| `api_get(service, path)`, `api_post(service, path, body)` | Call a configured service |
| `llm(prompt, model="")`, `llm_result(...)`, `decide(question, state)`, `judge(...)` | Model calls |
| `read_text`, `write_text`, `append_text`, `read_json`, `write_json`, `exists`, `list_files`, `delete_file`, `open` | Files, confined to `datauser` |
| `NoValue`, `json`, `math`, `re` | Utilities |
| `report_progress("Article 12/30")` | Show a short status message while a saved network block runs. Do not include private data. |

```python
outputs['result'] = NoValue
if not exists('prompts.txt'):
    return
items = read_text('prompts.txt').splitlines()
i = read_json('prompts.idx.json', default=0)
outputs['result'] = items[i % len(items)]
write_json('prompts.idx.json', (i + 1) % len(items))
```

State kept in a file survives between runs, which is how a network steps through a list one item per run.

## MediaWiki conversion

The `MediaWikiToJSON` template converts KoreReference's `<<<TABLE>>>...<<<ENDTABLE>>>` table markers into `table` blocks. Each table contains rows of cells with inline content; header cells are flagged, and `rowspan`/`colspan` are preserved when present. The Factory74 RandomWiki renderer turns these blocks into HTML table elements without inserting source HTML.

Use **MediaWiki to HTML** for email networks. It shares the table parser with
`MediaWikiToJSON` and emits real HTML tables with captions, merged cells, borders,
padding and shaded headers using inline email-compatible styles. Article headings,
lists and compact references remain intact; cell text is escaped rather than
inserting source HTML. Malformed table markers fail the block before email delivery.
The HTML converter renders equations as selectable text with inline styles.
Aligned equations keep their row breaks, and older imports with flattened
maths followed by a matching TeX annotation display the expression once.
The JSON converter emits inline `math` nodes containing `latex`, `display` and
plain `text`. Custom renderers can display `text` as a fallback. Both converters
use the shared KoreCommon renderer. Unsupported notation remains escaped text.
Known stock copies of the previous converters upgrade on execution. Custom
blocks retain their saved code.

## Triggers and exits

Triggers are the flow control of a diagram; connections only share values. A trigger (`{name, source_node, target_node}`) links an **exit** of a block to another block **in the same network**. Draw one by clicking an exit dot on a block and then the left trigger dot of the target.

- `next` is the default exit (the right-hand dot of the NEXT bar). It runs its target when the block completes successfully, and the target's own `next` after it. A block has at most one `next` target and a block can follow at most one block.
- Named exits are added with **+ Exit** in the block editor. They never fire by themselves; a Python block activates one with `trigger('name')` (this is how IF and LOOP blocks are built, e.g. `then`/`else`, or `each`). The call waits for the linked flow and raises if it fails.
- Code names only its own exits; where an exit leads is set by the diagram.
- Shared data: a fired block reads its connections' latest outputs (or port defaults). Set `outputs[...]` before calling `trigger()`; they are published to the target immediately.
- **Run network** schedules every block once. Trigger links establish execution order, and a target that is reached early through `next` or `trigger()` is not run again in the normal pass. Named exits still only fire immediately when their source block calls `trigger('name')`.
- Manual play runs only that block and does not follow `next`; exits it fires from code still run.
- In the editor, **Run network** shows the current block and progress, stopping on failure. **Step** runs the first unfinished block in dependency order, including `next` targets.
- Timeouts: time spent inside `trigger()` calls does not count against the calling block's limit, and a fired flow respects the overall run deadline.
- Edit/run mode: while a trigger-capable block or network runs, saving or deleting that network returns HTTP 409, and so does starting a second run of it. Trigger loops are rejected on save.
- Older networks are converted on load: a block whose code calls `trigger(...)` keeps its triggers as named exits; otherwise its first trigger becomes `next` and the rest become exits.
- Internal endpoint: `POST /api/internal/trigger` (used by the block sandbox with a per-run token).

## Execution

**Run network** schedules each block in dependency order. A loop can call a named exit repeatedly; the writer it triggers is not run again in the normal pass. Each Python block runs in a fresh subprocess with a 30-minute limit. The default server-side run limit is one hour. For long batches, set `run_timeout_seconds` in the network JSON (1–21600 seconds). The same limit applies to a manually started block and all its triggered children together. Caller timeouts are independent. This is bounded, trusted-local execution, not a security boundary.

Native LLM blocks and Python `llm()` / `llm_result()` calls use KoreLLM's generation limits (up to 15 minutes per call, separate from queue time). Omit `timeout` to inherit the hub limit; supply a shorter timeout in seconds only when required. The enclosing block and network deadlines still apply.

## API

| Endpoint | Purpose |
|---|---|
| `GET/POST /api/networks` | List and create |
| `GET/PUT/DELETE /api/networks/{id}` | Read, save, delete |
| `POST /api/networks/{id}/run` | Run a whole network |
| `GET /api/networks/{id}/progress` | Current block, elapsed seconds and optional progress message, including nested trigger calls. The editor checks every two seconds, including after refresh. |
| `POST /api/validate` | Check a network draft supplied in the network field |
| `POST /api/validate-node` | Check a node with its resolved inputs |
| `POST /api/run-node` | Run one block with given inputs |

## UI

The left pane contains Networks, Nodes and Templates. The right pane contains Data, Blocks, Checks and Timeline. Drag the splitters to resize the panels.

## Data

Networks are JSON files in `datauser/KoreNetworks/`. Block templates (the UI Templates tab: `GET/POST /api/templates`, `DELETE /api/templates/{id}`) are in `datauser/KoreNetworkTemplates/templates.json`, seeded with starter blocks on first use. `POST /api/networks/{id}/duplicate` copies a network as "Title (n)". The UI reopens the last viewed network and sizes the canvas to all nodes plus a 1000px margin.

## Troubleshooting

| Problem | What to check |
|---|---|
| Unknown service error | The name matches a service in `config/korestack_config.json` |
| LLM or Decision block fails | KoreLLM is running and its models are configured; check its queue and activity timeline |
| File helper cannot find a file | Paths are relative to the `datauser` root |
| Downstream block did not run | An upstream port was `NoValue` |

## Run state

Block results and edited port values are saved per network to `datacontrol/koreagentnetwork/runstate/<id>.json` (`GET/PUT /api/networks/{id}/state`) after every block run, so they survive page navigation and restarts. Deleting a network deletes its state.
