# KoreAgent2

Run `KoreAgent2` from KoreStack (default `http://127.0.0.1:29622/`) or run
`.\.venv\Scripts\python.exe .\KoreAgent2\main.py` from the repository root.
Start the updated KoreChat and KoreLLM first. Both a chat model and a
decision model must be configured in KoreLLM.

KoreAgent2 runs without the original `KoreAgent/` source tree or process.
It uses the shared [browser assets](../KoreUI/KoreAgent/ui/) and suite
libraries. The legacy service is archived and cannot start. There is no persistent
worker, task API, saved tool selection, shadow router or v1 planner here.

## Runtime layout

- [main.py](main.py) launches the local [application](app/main.py).
  [api](app/api/) and [input_layer](app/input_layer/) host the HTTP API,
  KoreChat event worker, slash commands and live logs.
- [agent](app/agent/) owns run context, permissions, cancellation, result
  reading and tool dispatch. [sessions](app/sessions/) manages chat state.
- [system_skills](app/system_skills/) contains the six built-in skill
  families. The local catalogue builder refreshes them from their `skill.md`
  files. Service manifests register directly with Agent2 at
  `POST /api/skill-manager/ingest` via [KoreCommon](../KoreCommon/skill_registration.py).
- `KOREAGENT2_DATA_DIR` (default `datacontrol/koreagent2`) holds the registry,
  catalogue export, queue and logs. Fresh installations keep Working Data
  collections there too. Existing installations continue to use the previous
  `datacontrol/koreagent/datasets.db` if no new database exists. This is
  runtime data outside the legacy source folder; do not delete it.

KoreChat owns history. A new Agent2 chat uses `agent_version: 2` and the
`webchat2_` external ID prefix. The `agent2` consumer claims only its own
events. Existing Agent1 and unmarked conversations retain their ownership.
They are not processed by Agent2 while Agent1 is offline.

The chat panel renders Markdown in live and restored replies. Prompts, logs
and stored messages remain plain text. Only HTTP(S) links are clickable;
raw HTML is displayed as text and remote images are not loaded.

## One prompt

1. [Catalogue](catalogue.py) groups permitted functions by registered skill.
   Skill descriptions, not function identifiers, define the category questions.
2. [Turn](turn.py) asks the decision model to score each category against the
   request, recent conversation, Working Data inventory and recent evidence.
   Consecutive identical requests retry from the original context for both
   models. KoreChat retains the full transcript. This does not undo prior actions.
   Each `noul` score at least 0.5 exposes that category's schemas for this step
   only. Zero selected categories is a valid text-only step.
3. The chat model answers or makes native calls within that set. The executor
   validates the calls and records results. After each batch return to step 2.
   Long results stay in memory for this turn. The preview uses 6,500 to
   24,000 source characters depending on context size, indexes wiki-style
   headings and jumps to a heading named in the request when possible.
   `read_result` remains available for these results even if no category is
   selected. Read by character offset or search for a literal `query` from
   an optional offset (case-insensitive). This never repeats the source call.

The live Log panel shows scoring and chat stages, category probabilities,
offered functions, tool calls, result sizes, errors and the final run status.
Tool output previews and the final answer stay in the saved run log rather
than being rebroadcast on the live log stream.
Invalid or missing probabilities, unavailable inference, or exceeding the
64-question provider limit stop the turn. No fallback planner or automatic
whole-turn retry runs. Check the log before retrying a partially completed
operation. Run success is not a factual correctness score.

## Checking category selection

From the repository root, run the [selection benchmark](../Data/datacontrol/koreunittest/tests/KoreAgent/test_agent2.py)
against the configured KoreLLM decision model and local registry. Set
`KOREAGENT2_CASES` to choose the workload:

| Cases | Coverage |
| ---: | --- |
| 20 | Original regression prompts |
| 80 | Development set, including the original 20 |
| 100 | Default: development plus 20 holdout cases |
| 1000 | All 100 plus 30 task patterns across 30 topics |

Use 80 when tuning descriptions. Keep the holdout out of tuning and report
synthetic results separately: topic variations aren't independent task designs.
Each case uses one real decision inference, so the largest run can take around
50 minutes at three seconds per decision.

```powershell
$env:KOREAGENT2_LIVE = '1'
$env:KOREAGENT2_CASES = '100'
try {
    .\.venv\Scripts\python.exe -m KoreUnitTest.run_file Data\datacontrol\koreunittest\tests\KoreAgent\test_agent2.py
} finally {
    Remove-Item Env:KOREAGENT2_LIVE, Env:KOREAGENT2_CASES
}
```

The core set adds implicit requests, source constraints, multi-capability tasks,
no-tool prompts, follow-ups and reassessments. Reassessments inject simulated
prior tool evidence at the decision boundary; they do not run a full conversation.
The test checks the actual function schemas offered for that decision. It requires
specific functions, allows related categories and rejects unrelated categories.
For completed operations it expects no further tools. Each mismatch fails a
subtest. Output shows scores for selected and required categories, missing tools,
extra categories, time, tool counts, aggregate tokens and results by family.
The test stops before chat inference or tool execution; it does not grade answers.
The live test is opt-in so normal unit runs need neither a model nor a populated
service registry. Compare runs with the same decision model and available skills.

Describe when a capability is useful in the service manifest's
`selection_description`, or in the built-in skill's `Purpose` section.
Include implicit requests and limits on the source or operation. Running
services normally refresh their manifests every 30 seconds. Restart KoreAgent2
after changing the question template.
