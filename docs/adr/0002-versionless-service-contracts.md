# ADR 0002: Versionless service contracts

- Status: Accepted

## Context

KoreStack is upgraded as one coordinated system. API version numbers would not
provide an independently supported compatibility boundary and could imply
compatibility promises the suite does not maintain.

## Decision

- Do not add numeric API versions to routes, request/response payloads, or schema
  identifiers.
- Publish each service's current routes and schemas through generated OpenAPI.
  The required OpenAPI `info.version` value is the fixed string `unversioned`.
- Update producers, in-repository callers, and tests together for a contract
  change; do not retain parallel compatibility routes.
- Use the shared structured error envelope and publish timeout, retry, and
  idempotency rules for every operation.

## Consequences

There is one current contract per service and no rolling cross-version
compatibility layer. Deployments must update service producers and callers
together and validate the generated OpenAPI contracts in tests.
