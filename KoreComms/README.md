# KoreComms

KoreComms is the external communications subsystem. It owns the integration surface for inbound and outbound messaging channels and bridges those conversations into the local KoreChat and KoreAgent workflow.

## Why it exists

The agent should not talk directly to Gmail, Discord, or other external systems. KoreComms isolates that risk, keeps credentials and adapter logic in one place, and converts channel activity into local suite events.

## What it does

- Polls or receives messages from supported interfaces
- Stores local conversation metadata and interface state
- Bridges inbound messages into KoreChat-backed agent conversations
- Delivers outbound messages once the agent marks them ready
- Provides browser pages for conversations, connections, compose, and activity

## Role in the suite

KoreComms (port 29609) is the only service that talks to Discord, Gmail, SFTP, and similar channels. Inbound traffic becomes KoreChat conversations and events that KoreAgent processes; replies the agent marks ready are delivered back out. KoreStack starts it with the rest of the suite.

## Architecture

| Element | Role |
|---|---|
| `interfaces/` | One adapter per channel (manual, Discord, Gmail, SFTP file) |
| Poller and queue manager | Background polling and ordered delivery |
| Database and crypto | Local interface state, conversation metadata, encrypted credentials |
| KoreChat client | Bridges messages into the canonical thread record |
| Browser pages | Conversations, connections, compose, and activity |

## Service contract

KoreComms owns transport adapters and delivery state, while KoreChat remains the canonical thread record.

- inbound channel traffic is translated into local conversations and events
- outbound delivery happens only after the agent writes a draft and marks it ready
- browser pages exist for operators to inspect conversations, configure interfaces, and inject manual messages

### Conversation and mailbox retention

KoreChat owns the shared inactivity limit (1, 3, 7 or 30 days, default 7).
Its hourly cleanup skips protected chats and pending work. Manual deletion and
expiry both queue a durable `conversation_deleted` event. KoreComms matches the
original chat ID **and** external name before removing local messages. Deleting
from KoreComms first confirms deletion or absence in KoreChat. Clearing history
alone is not a conversation deletion.

Connections, distribution lists and configured delivery bindings survive.
External message IDs remain to prevent repeat imports and sends. An old local
conversation with no matching chat can be removed manually in KoreComms.

In **Connections**, edit an email connection and choose **Mailbox cleanup**:

- **Keep original** (default, including existing connections): remove local copies only.
- **Move to Trash**: Gmail or IMAP with MOVE and a unique designated Trash folder.
  The provider controls how long items stay in Trash.
- **Permanently delete**: Gmail, IMAP with UIDPLUS, or POP3 with stable UIDL.
  This bypasses Trash. POP3 cannot move mail to Trash.

Re-authorise Gmail after changing policy. Trash requires Gmail modify access;
permanent deletion requires full mail access. Only verified inbound originals
are targeted, never entire threads or sent copies. Older messages without
mailbox references are kept remotely. The Activity log reports skipped items,
successful operations and retries. Failed operations retain only their routing
references and retry with backoff. Disabled connections pause mailbox work;
changing policy cancels pending actions for the previous policy.

### Email message contracts

Classic Email and Gmail use JSON Schema contracts shared by their adapters and the KoreComms poller:

- [`schemas/email.received.schema.json`](schemas/email.received.schema.json) describes the `email.received` event. Its `source` identifies the connection; `message` includes sender, From/Reply-To, To/Cc, subject, normalized body, MIME content type, reply references, and a small allow-list of useful headers.
- [`schemas/email.send.schema.json`](schemas/email.send.schema.json) describes the `email.send` command used by email adapters, including recipient, subject, content, content type, and optional reply/thread references.

The adapters emit or consume these contracts, and KoreComms validates them at the inbound poller and outbound email adapter boundaries. The public `POST /api/send` request remains backward-compatible (`interface_id`, `recipient` or `distribution_list_id`, `subject`, and `content`); KoreComms resolves distribution-list recipients and maps each delivery to an `email.send` command. The message body is normalized to plain text on receipt; quoted prior messages are removed before the latest reply is appended to KoreChat, while `content_type` records the selected MIME body type. When email thread headers do not identify an existing conversation, reply messages can be matched by normalized subject and sender. Raw, unfiltered message headers are not exposed.


### Email delivery and recovery

KoreComms queues inbound email in its local database before advancing the Gmail
poll cursor. IMAP reads use PEEK and mark previously imported messages read on
the next poll. Pending messages are retried in order. After KoreChat accepts
an email, KoreComms replaces the queued body with routing metadata. KoreChat
uses a stable import key to avoid duplicate messages, newsletter context and
response events if an acknowledgement is lost.

Each email has its own response event. The agent receives the new text,
participant details and history up to that email. Its draft identifies the
specific parent, so a later arrival cannot change the reply address or thread
headers. Failed responses stay in the operator transcript and are not sent.
The sender polls outstanding drafts by message ID. A recorded delivery is
not resent if updating KoreChat fails. A provider interruption before a
delivery receipt is recorded can still leave delivery uncertain.

Restart KoreChat, KoreAgent and KoreComms together for this change. KoreComms
applies its database migration automatically. Previously lost messages are
not reconstructed from old deduplication records.

## Install and configuration

- KoreComms reads host, port, and related service URLs from `config/korestack_config.json`
- Interface-specific credentials are configured through the subsystem itself and stored locally
- KoreComms depends on KoreChat for canonical thread history and event coordination

## New user notes

- Start with the manual interface first before wiring external providers
- Add one connection at a time and confirm send and receive flows before enabling more channels
- Treat external secrets and OAuth credentials as local environment state, not repository defaults
- An SFTP file connection is output-only: every delivery replaces its configured absolute remote file.
  Its server host key must be present in the service account's `known_hosts` file.

## Troubleshooting

| Problem | What to check |
|---|---|
| Connection polling appears idle | Confirm the interface is configured, enabled, and has valid credentials |
| Replies do not get delivered | Check KoreChat connectivity and whether outbound events are being produced |
| UI works but external channel traffic does not | Verify network access, credentials, and channel identifiers for that interface |
| Service starts but cannot bind | Confirm `services.korecomms.port` is free |

