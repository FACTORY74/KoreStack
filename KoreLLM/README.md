# KoreLLM

KoreLLM admits individual model calls, not whole conversations or workflows. Start
KoreStack normally, or include `korellm` before `koreagent` in a custom service list.
Open **LLM** in the shared navigation or **Activity & models** on KoreStack.
The default URL is `http://127.0.0.1:29619/ui`. Run one hub process per data root.

## Reading the chart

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
| 2 | Manually run networks, stateless work packets |
| 3 | KoreCron networks, KoreTex |
| 4 | Persistent worker |

The oldest request at the highest effective priority runs next. Waiting earns
one priority level every two minutes, up to priority 1. **Pause background**
holds P3 and P4 even after promotion. Deadlines still apply. Only waiting calls
can be cancelled. A new arrival never interrupts a running generation.
Requests arriving during a model preload or unload wait for it to finish.
There are at most 128 waiting calls. Configure 1–4 slots only after measuring
the provider's real capacity. Two resident models do not imply two independent GPUs.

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

- `GET /api/activity?seconds=3600` accepts 900, 3600, 21600, 86400 or 604800.
- `POST /api/queue/pause` accepts `{"paused":true}`; `DELETE /api/queue/{id}` cancels a waiter.
- `GET` and `PATCH /api/config` read and change provider, loopback base URL,
  chat/decision models and concurrency. Changes require an idle hub.
- `GET /api/models` lists available and resident models. `POST /api/models/preload`
  and `/api/models/unload` take `{"model":"..."}`. Residency control and the
  specialised System One decision API require Ollama; OpenAI-compatible local
  servers support chat and generation, not those extensions.

On first start the hub imports model names and host from the KoreAgent config.
Subsequent choices live in `datacontrol/korellm/settings.json`. The hub keeps
seven days of timing, source/job labels, model, status and token counts in
`activity.sqlite3`. Use non-sensitive identifiers for labels. Prompts and
completions are not written to this history. After a restart unfinished entries
are marked interrupted, not replayed. Keep the service on the trusted local host.
