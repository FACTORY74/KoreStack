# ADR 0003: Explicit SQLite schema migrations

- Status: Accepted

## Context

Startup-time column checks make schema history implicit and can leave partial
changes if a multi-step update fails. Each service must be able to identify the
schema version it supports and either advance safely or report why it cannot.

## Decision

- Store each SQLite database's schema version in `PRAGMA user_version`.
- Define migrations as a contiguous sequence starting at version 1. Migration 1
  adopts the existing unversioned schema and data; subsequent schema changes
  append new migrations rather than adding checks to routine startup paths.
- Run each pending migration in its own `BEGIN IMMEDIATE` transaction and
  advance `user_version` in that same transaction.
- On failure, roll back the current migration and surface the error. Reject a
  database whose schema version is newer than the running code supports.
- Keep migration definitions with the service that owns the database. A service
  with multiple databases, such as KoreFeed, versions each database separately.
- Before a destructive schema change, use the documented datacontrol backup
  and restore procedure.

## Consequences

Schema evolution is explicit and ordered, and a migration cannot be marked
complete unless its changes commit. Startup may fail instead of silently
continuing with an unsupported or partially migrated schema. Recovery from a
failed migration uses the transaction rollback; recovery from an incompatible
or destructive change uses the operator's datacontrol snapshot.
