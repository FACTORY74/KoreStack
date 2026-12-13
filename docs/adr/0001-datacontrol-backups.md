# ADR 0001: Datacontrol backup and recovery

- Status: Accepted

## Context

KoreStack persists service-owned databases and operational state under
`datacontrol`, while user-owned documents and files live separately under
`datauser`. A live filesystem copy can capture inconsistent SQLite state, and
there was no tested restore procedure.

## Decision

- Provide a manually invoked full snapshot and restore utility for `datacontrol`.
- Require services to be stopped for both operations; the operator confirms this
  explicitly.
- Store archives in a configured external directory, separate from the
  repository and both data roots.
- Retain 30 days of timestamped snapshots, pruning only archives created by the
  utility after a new snapshot succeeds.
- Exclude `datauser`; its backup and restore remain the operator's external
  responsibility.
- Exclude repository code/configuration and rebuildable indexes outside
  `datacontrol`.
- Refuse to overwrite an existing restore target and validate archive paths
  before extraction.

## Consequences

This provides a tested offline recovery path for service-owned state but does
not provide automatic or point-in-time backups. Operators must separately
protect `datauser`, stop all services, configure an external destination, and
preserve repository configuration and verify restored services and application
data.
