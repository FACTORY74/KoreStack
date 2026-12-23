# KoreChat

KoreChat is the conversation-state service. It is the canonical durable store of conversations, messages, and events shared by KoreAgent and KoreComms.

## Role in the suite

KoreAgent reasons and acts without owning thread storage. KoreComms turns external messages into KoreChat conversations and events, and delivers replies the agent has marked ready. The browser UIs also read and write threads here.

## Architecture

| Element | Responsibility |
|---|---|
| Conversations | Metadata, external-id lookup, input history, session fields |
| Messages | Append-only history per conversation |
| Events | Queue-style records that cooperating services claim and complete |
| Browser UI | Thread and activity inspection, with a live `/stream` |

## Key API

| Endpoint | Purpose |
|---|---|
| `/api/conversations` | Create, list, get, update, delete; `/by-external-id/{id}` lookup |
| `/api/conversations/{id}/messages`, `/turns` | Append and read messages |
| `/api/events`, `/api/events/next`, `/api/events/{id}/complete` | Event post, claim, and completion |
| `/api/maintenance/retention` | GET preview or PATCH `{"days":7}` to save and preview |
| `/api/maintenance/retention/cleanup` | POST `{"days":7,"ids":[12,34]}` to delete still-eligible preview IDs |
| `/status`, `/ui` | Health and browser UI |

Conversation and event routes without the `/api` prefix are retained for older callers.

## Conversation retention

KoreChat stores one retention period in SQLite: 1, 3, 7 (default), or 30 days. The server checks hourly, starting one hour after startup, even with no browser open. Saving the setting does not delete anything. The former browser-triggered `default-chat-cull` endpoint is retired.

Age uses last activity, falling back to creation time. Subject and external ID never set protection. Existing flags are preserved; setting `protected` alone does not refresh activity. Retention skips protected conversations, agent work, pending or claimed events, and unsent drafts or pending deliveries. Explicit DELETE still works for protected conversations.

The preview returns `days`, `candidates` and the number of old protected conversations (`protected_count`). Cleanup rechecks eligibility in a write transaction and returns `deleted_count` and `deleted_ids`; refresh on HTTP 409 if the period changed.

Each deletion commits a pending `conversation_deleted` event in the same transaction, then emits `conv_deleted` over SSE. The event is internal only: `POST /events` cannot create it. KoreComms claims it via `/events/next?claimed_by=korecomms`. The event's `conversation_id` is null; decode its JSON string `payload` to read `{"conversation_id":12,"external_id":"..."}` (empty string if absent). No conversation lookup is needed. Unacknowledged claims become pending after the claim timeout; consumers must handle redelivery.

## Data

SQLite store under `<dataroot>/datacontrol/korechat`.

## Troubleshooting

| Problem | What to check |
|---|---|
| Agent history missing | KoreAgent and KoreChat use the same data root |
| Events never complete | The consumer is claiming through `/api/events/next` and completing them |
| UI shows nothing | KoreChat is healthy on the landing page |
