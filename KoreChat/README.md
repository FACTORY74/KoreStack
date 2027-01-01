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

## Agent versions

`GET /status` advertises `"agent_versions": [1, 2]`. An Agent2 worker must check for `2` before polling: older servers may treat an unknown claimant as a general consumer.

`POST /api/conversations` takes `agent_version` **in the JSON body**, e.g. `{"channel_type":"webchat","external_id":"webchat2_demo","agent_version":2}`. Only integers 1 and 2 are accepted (422 otherwise). Omission and migration of existing conversations both select 1. External IDs remain globally unique and opaque; the `webchat2_` prefix does not select a version. Repeating creation for the same external ID returns the existing conversation for the same version, or 409 for another version. Conversation objects include `agent_version`; supplying it in a PATCH body returns 422.

Both API prefixes accept the optional query `?agent_version=1` or `?agent_version=2`:

- `GET /conversations` filters before pagination. Omit the query to list both versions.
- All operations on `/conversations/{id}` and its `/detail`, `/history`, `/input-history`, `/messages` and `/turns` routes, plus `GET /conversations/by-external-id/{external_id}` and its `/turns`, return 404 on a version mismatch, without writing.
- The same guard applies to `PATCH /messages/{id}`, `POST /events` (requires a matching conversation when guarded), and `POST /events/{id}/complete`. `GET /events` filters by version, or returns 404 for a specified `conversation_id` outside that version.

Invalid versions return 422. Omission preserves unguarded access; this is a client consistency check, not authentication.

`GET /events/next` routes by **claimed_by**, not the optional query. `agent` claims only version 1, `agent2` only version 2. Both claim `response_needed`, `compress_needed` and `conversation_closed` for existing conversations, returning 204 when none qualify. Correlated responses include only the targeted inbound message, other responses the latest 500 messages, and compression and closure the full history. KoreComms continues to claim `outbound_ready` and `conversation_deleted` across versions; other consumers retain their previous rules.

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
