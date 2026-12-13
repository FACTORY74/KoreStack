# KoreStack Service API Contracts

The versionless policy is recorded in
[ADR 0002](adr/0002-versionless-service-contracts.md).

KoreStack is deployed and upgraded as one coordinated system. Service APIs do not
carry API-version numbers in paths, payloads, or schema identifiers. A contract
change updates its producer, all in-repository callers, and the relevant tests in
the same release.

## Contract source

Each FastAPI service publishes its current contract at `/openapi.json`. The
generated OpenAPI document is the source of truth for routes, request bodies,
response shapes, and error responses. JSON request bodies should use Pydantic
models, and stable service-to-service responses should use explicit response
models so callers do not depend on accidental implementation details.
Each operation also publishes an `x-kore-call-policy` describing its finite
timeout requirement, retry rule, and default idempotency class.
OpenAPI requires an `info.version` field; every service sets it to the fixed
`unversioned` value, which is not an API compatibility token.

When changing an operation, update its callers and tests in the same change.
Additive optional fields are preferred when they do not obscure a semantic
change. Renaming or removing fields, changing meanings, or changing operation
semantics is a coordinated breaking change; do not retain compatibility aliases
or versioned parallel routes.

## Errors

All service API errors use this envelope:

```json
{
  "error": {
    "code": "not_found",
    "message": "Network not found"
  }
}
```

`error.code` is a stable machine-readable identifier and `error.message` is
operator-readable. `error.details` is optional and contains structured
validation or operation context; it must not contain submitted secrets.

Standard codes include `bad_request`, `unauthorized`, `forbidden`, `not_found`,
`method_not_allowed`, `conflict`, `payload_too_large`,
`unsupported_media_type`, `invalid_request`, `rate_limited`,
`internal_error`, `bad_gateway`, `service_unavailable`, and
`gateway_timeout`. Request validation errors use HTTP 422 and include field
locations, messages, and types in `error.details`. Unexpected server errors
return a generic message and are logged by the service.

## Timeouts, retries, and idempotency

Every service-to-service HTTP call must set a finite, operation-appropriate
timeout. Long-running synchronous operations must use an explicitly longer
timeout; a client timeout does not prove that the server stopped processing.

GET, HEAD, and OPTIONS operations must not cause state changes and may be
retried a bounded number of times with backoff when the caller still has time
remaining. POST operations are not automatically retryable: after a timeout or
connection loss, the outcome is unknown, so the caller must inspect current
state before submitting again. PUT and DELETE may be retried only when the
specific operation is idempotent and repeating it with the same input has the
same effect. No operation may claim idempotency-key support unless it
implements and documents deduplication.

Mutating endpoints must document their effect and retry safety in their
operation description and tests. When an operation cannot safely be retried,
callers must report the uncertain outcome rather than silently resubmitting it.

## Email event and command schemas

KoreComms validates `email.received` events before forwarding them and validates
`email.send` commands before provider delivery. These schemas are versionless
and follow the same coordinated-change rule as service APIs.
