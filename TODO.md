# Project review: architectural decisions

## Durable scheduled execution

KoreCron records the scheduled time after starting a daemon thread, while the
running status exists only in memory. A crash between dispatch and completion
can therefore leave an uncertain outcome, and a crash between dispatch and the
state write can cause another dispatch after restart. See
[KoreCron/main.py](KoreCron/main.py).

Decide whether schedules should provide at-most-once or at-least-once delivery,
how missed runs should be handled, and which destinations can accept an
idempotency key. Design a durable run record and recovery protocol around that
choice. Test crashes before dispatch, after dispatch and after completion,
including side effects whose outcome is unknown.

## Network deadlines and cancellation

Nested network triggers wait on a synchronous HTTP request without a socket
timeout. Their active time is excluded from the caller block's timeout, and
the network deadline is extended by child time in the normal network pass.
See [runtime.py](KoreAgentNetwork/app/runtime.py). A stalled trigger or a
long chain can therefore exceed the stated wall-clock run limit.

Decide whether limits represent total wall-clock time or active block time,
and define cancellation and cleanup across nested runs. Enforce the chosen
budget end to end, including subprocesses and in-flight service calls, and test
stalled children, nested triggers, and a caller disconnect.

## Service readiness contract

The shared readiness endpoint reports ready by default when no readiness getter
is supplied ([service_app.py](KoreCommon/service_app.py)). Decide which local
resources and upstream dependencies must be available for each service to
accept work, and whether degraded dependencies should affect routing or only
the dashboard. Implement and test those service-specific checks so startup
ordering and recovery reflect actual readiness.
