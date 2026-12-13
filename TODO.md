# KoreStack — Top 15 Improvement Areas

Ranked by risk and operational impact. Item 1 is complete. Security-oriented
items are deferred to a separate pass; active work continues in original rank
order. Deferred items remain below so they are not lost.

## Active pass

14. [ ] **P2 — Verify the Python 3.15+ dependency/runtime matrix.** The
    hash-pinned lock, runtime declaration, and CI matrix are in place; confirm
    the floor/latest runs pass on Windows, macOS, and Linux.
    Evidence: [requirements.in](requirements.in#L1-L30),
    [requirements.txt](requirements.txt#L1-L4),
    [README.md](README.md#L9),
    [.github/workflows/service-tests.yml](.github/workflows/service-tests.yml#L1-L14).

## Deferred to separate security pass

2. [ ] **P0 — Authorize privileged API requests.** Define and enforce
   authorization for code execution, workflow execution, debugging, and
   state-changing endpoints; include browser-write protection.
   Evidence: [KoreCode/app/server.py](KoreCode/app/server.py#L621-L639),
   [KoreAgentNetwork/app/server.py](KoreAgentNetwork/app/server.py#L185-L217),
   [docs/Design.md](docs/Design.md#L107-L115).

3. [ ] **P0 — Isolate executable code and workflows.** Add process, memory,
   filesystem, and capability limits beyond the existing timeout so an
   executed script cannot consume unbounded host resources or access unrelated
   data.
   Evidence: [KoreAgentNetwork/app/runtime.py](KoreAgentNetwork/app/runtime.py#L183-L189),
   [KoreCode/app/workspace_service.py](KoreCode/app/workspace_service.py#L475-L486).

4. [ ] **P0 — Enforce safe, bounded web-fetch policy.** Validate resolved
   destinations before connecting and after redirects; reject private and
   reserved addresses, and cap redirects, response bytes, decompressed size,
   and time.
   Evidence: [KoreLiveWeb/app/web_fetch.py](KoreLiveWeb/app/web_fetch.py#L169-L182),
   [KoreLiveWeb/app/webpage_utils.py](KoreLiveWeb/app/webpage_utils.py#L197-L214),
   [docs/Design.md](docs/Design.md#L117-L125).

9. [ ] **P1 — Attribute privileged and egress actions.** Propagate initiating
   user/workflow identity and record consistent audit events for execution,
   state changes, external communications, and fetches.
   Evidence: [KoreCode/app/server.py](KoreCode/app/server.py#L621-L629),
   [KoreAgentNetwork/app/server.py](KoreAgentNetwork/app/server.py#L185-L197),
   [docs/Design.md](docs/Design.md#L77-L78).

10. [ ] **P1 — Publish an egress and data-flow inventory.** Document each
    external destination, data class sent, triggering feature, operator
    control, and retention behavior across web, communications, MCP, and model
    integrations.
    Evidence: [docs/Requirements.md](docs/Requirements.md#L44-L50),
    [docs/Requirements.md](docs/Requirements.md#L100).

15. [ ] **P2 — Record required architecture decisions.** Add ADRs for trust
    boundaries, egress, execution, model policy, and any remaining persistence
    or API compatibility decisions. Existing ADRs cover backups, SQLite
    migrations, and versionless service contracts.
    Evidence: [README.md](README.md#L113-L119),
    [docs/Design.md](docs/Design.md#L164-L175).
