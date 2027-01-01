# KoreLLM

## Research performance

The activity page groups KoreAgent runs by lookup or multi-query research within the selected time range. Runs that use both are counted once under multi-query. Averages use completed runs. Search failures, empty searches and keyword coverage include all reported runs. Coverage applies only to the original questions sent to `koredata_research`. It does not measure factual accuracy.

KoreAgent attaches counts, elapsed time and token usage to the last model call via `POST /api/calls/{key}/research`. The metrics share that call's retention period and contain no prompts, source names or passage text. Standalone runs and older calls without measurements are excluded. The aggregate is available in the `research` field of `GET /api/activity`.

## Running KoreLLM

KoreLLM admits individual model calls, not whole conversations or workflows. Start
KoreStack normally, or include `korellm` before `koreagent` in a custom service list.
Open **LLM** in the shared navigation or **Activity & models** on KoreStack.
The default URL is `http://127.0.0.1:29619/ui`. Run one hub process per data root.

Choose **Provider & models → Chat model** to save the suite default immediately.
Both model dropdowns load from the saved provider. Use **List models** to
refresh them after installing a model. **Decision model** uses **Save changes**;
only **Chat model** saves automatically. A running prompt finishes on its original model; if several
slots are active, the scheduler waits for all of them. The latest selection
then applies to waiting and new chat and generation requests, not decisions.
Selecting a default does not force a preload or unload.

**Loaded now** and the model inventory follow the configured Ollama server's
`/api/ps` every two seconds while the dashboard is visible. Compare with
`ollama ps` against the same host. Models loaded outside KoreLLM appear here too.

## Reading the chart

**Last** defaults to 24 hours. The browser remembers the selected range across
visits, including after a browser restart, unless site storage is cleared.

The default is **one inference slot**. A minute containing 45 seconds of model
work and 30 seconds of queueing shows 0.75 active, 0.50 waiting and 1.25 demand.
Demand above 1 means requests overlap beyond a single slot's capacity, not that
the GPU exceeds 100% utilisation. Bars use fixed clock intervals. The last bar
accumulates work against the full interval length; the chart advances by one
bar at the next boundary. Inspect the 24-hour or seven-day view, then
match busy periods to the network and block labels before moving a KoreCron job.
The graph and source totals cover the selected interval; the detailed timeline
shows the latest 200 calls. Today starts at local midnight. Token counts are
provider-reported, credited when requests finish.

## Scheduling

| Priority | Default callers |
| --- | --- |
| 1 | Interactive Agent, Chat and Code via the chat observer |
| 2 | Manually run networks and KoreDirect prompt tests |
| 3 | KoreCron networks, KoreTex |
| 4 | Persistent worker |

The oldest request at the highest effective priority runs next. Waiting earns
one priority level every two minutes, up to priority 1. **Pause background**
holds P3 and P4 even after promotion. Deadlines still apply. Only waiting calls
can be cancelled. A new arrival never interrupts a running generation.
Requests arriving during a model preload or unload wait for it to finish.
There are at most 128 waiting calls. Configure 1–4 slots only after measuring
the provider's real capacity. Two resident models do not imply two independent GPUs.

### Spare capacity

Priority 4 chat requests may opt in with `"opportunistic": true`. These requests receive HTTP 429 immediately if any call is waiting or running, background work is paused, model management is active or foreground work finished within the quiet period. They never join the ageing queue. Ordinary P4 requests retain their existing scheduling. Workspace calls are capped at 1,536 output tokens and request a timeout of at most 90 seconds. A running generation cannot be preempted. KoreAgent also checks the next scheduled KoreCron network when the scheduler is available.

The hub samples demand every 15 seconds while online and keeps eight weeks of quarter-hour counts by model, independently of raw call logs. Missing observations remain unknown. The activity API exposes the current estimate in `capacity`. After at least three matching weekday and time intervals with 40 or more unpaused samples each, average ordinary demand of 50% or more increases the quiet period from 15 to 90 seconds. Spare-capacity work is counted separately. This is a conservative admission heuristic, not a guarantee of uninterrupted time.

## Local API

Use the origin of the `korellm` suite URL, without its `/ui` suffix.
`POST /api/inference` accepts JSON, for example:

```json
{
  "source": "KoreAgentNetwork",
  "job": "Daily News / Summarise",
  "priority": 3,
  "kind": "chat",
  "messages": [{"role": "user", "content": "Reply with Ready."}],
  "timeout": 120,
  "queue_timeout": 900
}
```

`chat` accepts messages, tools, optional inline images and `format` (JSON or a
JSON schema). `generate` uses `prompt`. `decision` uses `state`, `questions`
and optional `images`. The configured model is selected automatically. Responses
include `model`, `response`, `message`, `finish_reason`, `prompt_tokens`,
`completion_tokens` and `tokens_per_second`. Decisions also return `answers`.
Chat with `stream: true` returns newline-delimited JSON `token` events followed by
one `result` or `error`. Use an HTTP timeout longer than queue plus provider
timeout. Provider I/O starts only after admission; application-level job and
network deadlines remain separate and may expire sooner.

### Generation limits

**Provider & models** sets the chat and generation ceilings: 131,072 output
tokens and 900 seconds by default. They are limits, not targets. Thinking
counts toward the token budget. The provider's context window is separate and
may limit output further. Increasing the output ceiling does not resize it.
At 30 tokens/s, 15 minutes allows at most about 27,000 generated tokens.

The clock starts at provider execution, not queue admission. The hard deadline
also applies to continuously streaming responses. Ollama streams internally
even for callers requesting a single JSON result, so arriving thinking tokens
keep the connection active without becoming visible answer text. Streaming
connections time out after 180 seconds without data, including the initial
wait. Progress is not a guarantee that the model is producing useful work.

`timeout` (seconds) and positive `options.num_predict` or `options.max_tokens`
can lower these limits for a particular request but cannot raise them.
System One decisions retain their independent timeout. The legacy Agent
`max_predict` setting is not imported for hosted inference.

- `GET /api/activity?seconds=3600` accepts 900, 3600, 21600, 86400 or 604800.
- `POST /api/queue/pause` accepts `{"paused":true}`; `DELETE /api/queue/{id}` cancels a waiter.
- `GET` and `PATCH /api/config` read and change provider, loopback base URL,
  chat/decision models, concurrency, `max_output_tokens` (1–131072) and
  `generation_timeout` (1–900 seconds). A `chat_model`-only patch is allowed
  during inference; other settings require an idle hub. Config reports the
  saved default, while activity reports `models.chat` and `models.pending_chat`.
  `GET /api/config?effective=true` reports an empty `decision_model` when the
  provider cannot serve decisions, without changing the saved selection.
- `GET /api/models/resident` returns the loaded model names in `resident`. An empty
  list means none are loaded, `null` means unsupported, and HTTP 502 indicates a provider error.
- `GET /api/models` lists available and resident models. `POST /api/models/preload`
  and `/api/models/unload` take `{"model":"..."}`. Residency control and the
  specialised System One decision API require Ollama; OpenAI-compatible local
  servers support chat and generation, not those extensions.

On first start the hub reads provider and model defaults from [korellm_config.json](../config/korellm_config.json).
Subsequent choices live in `datacontrol/korellm/settings.json`.

## Investigating a call

Select **View log** in the timeline, or `GET /api/calls/{id}` for the formatted
log. KoreLLM records the effective input when a request enters the queue. The
log includes source and job, model and provider configuration, runtime platform,
generation settings, deadlines, provider request, response and validation errors.
Streams show assembled output or partial data if interrupted by a provider error.
The footer reports queue and inference time, tokens and output tokens/s using
generation duration when available, otherwise elapsed inference time.

Successful responses include `call_id`. With `include_log: true`, the final
result or inference error also includes `call_log` so KoreAgent can insert it
between orchestration and tool events without a second request. Activity polling
returns metadata only. Calls made before detailed logging have no log to inspect.

**Private data:** full prompts, inline images, tool arguments and results, and
provider output can contain sensitive material. Keep the service and its data
directory private to the trusted local host. The hub stores compressed logs in
`datacontrol/korellm/activity.sqlite3` alongside seven days of activity. Startup
and call completion purge expired entries. Agent session logs are separate copies
with their own lifetime. Restarted calls are marked interrupted, not replayed.
