# KoreStack code review

13 December 2026 · reviewed revision `2767a7b1`

## Implementation follow-up

The findings below describe the original checkout. Line references and removed modules refer to the reviewed revision.

- KoreChat now supports bounded recent history and targeted replies. KoreAgent uses those queries to handle long conversations and overlapping prompts.
- KoreDocs, KoreGraph, skill registration and cron dispatch received functional fixes. A full test run also exposed a document revision collision on rapid saves. Updates now advance the revision before writing history.
- Blocking skills run off the event loop. KoreCode shares one pruned inventory between the menu and index. Task detail refreshes use an event cursor, and both test dashboards page through build history.
- Task execution moved out of HTTP routes. Shared helpers replace duplicate logic, unused handlers were removed, and the supervisor watches deletions and shared modules. Restart the supervisor to load its new watcher.
- Versioned tests take precedence over local copies at matching paths. Additional local tests remain available through KoreUnitTest. Tests for retired interfaces were replaced with checks against current behaviour.

On Windows, `python -m KoreUnitTest.run_suite` ran 460 tests in 71 files with no failures. Six browser entry points and an existing persistent task detail page loaded successfully. The GitHub Actions matrix and production-scale performance have not been verified.

## Original assessment

**Fix the message window first.** The agent can mark a new prompt answered without ever processing it. The next priorities are restoring test discovery, fixing advertised tools, and preventing a slow skill from stalling its service. Remove apparently unused implementations only after those checks are in place.

## 1. Correctness and reliability

| Priority | Finding and evidence | Recommended change and regression check |
|---|---|---|
| High | [KoreChat message_list](../KoreChat/app/db/messages.py#L228) reads every row oldest first, decodes all metadata, filters in Python and returns the first N. [KoreAgent](../KoreAgent/app/input_layer/koreconv_input.py#L650) replaces its event snapshot with this 500-message page and treats an outbound last message as proof the event was answered. In a 1,001-message alternating thread, my in-memory SQLite probe decoded all 1,001 rows and returned outbound 500 as the last row. The actual newest message was inbound 1,001. | Add explicit newest-window and after-ID queries. Select the newest matching rows in SQL and restore chronological order for the caller. Keep oldest-first paging for archival operations. Test an unanswered inbound at positions 501 and 1,001 and assert exactly one correct response. |
| High | [Reply observer](../KoreAgent/app/input_layer/routes_sessions.py#L227) polls [up to 1,000 messages](../KoreAgent/app/api/app.py#L405) once per second for up to 30 minutes. Replies beyond that first page cannot be seen. Two prompts in one conversation can also accept the same later outbound because only direction and ID ordering are checked. [Detail and external-ID turns](../KoreChat/app/db/conversations.py#L117) also truncate the oldest-first result. | Correlate replies with the triggering inbound ID or event ID. Use an event notification or a small incremental query. Test two rapid prompts in the same thread. Check the [compaction request](../KoreAgent/app/input_layer/koreconv_input.py#L485) separately. It sends `summarised=0`, which the [route](../KoreChat/app/api/routes_messages.py#L89) does not declare. |
| High | [KoreDocs table creation](../KoreDocs/app/documents/koresheet/document_ops.py#L449) raises `NameError` on a one-column table. The advertised [tool](../KoreDocs/app/mcp/tools_koresheet.py#L76) delegates to a helper that cannot resolve `_create_serialized_file`. The same fault exists at line 465. | Move the existing [shared writer](../KoreDocs/app/mcp/shared.py#L156) to a lower-level document module or inject it. Test creation, saved content and reopening through the registered tool. All 49 manifest names matched 49 handlers, which shows why name checks alone miss this. |
| High | [KoreGraph](../KoreData/KoreGraph/app/server.py#L315) uses `json` without importing it at lines 315, 782, 896 and 905. Book chunk decoding fails. [Script discovery](../KoreData/KoreGraph/app/server.py#L775) and status recording swallow the error. An isolated valid descriptor returned an empty list, then one script when the missing binding was supplied. | Import the module, catch specific file and decoding errors, and log the affected path. Test a valid descriptor beside a malformed one, a book chunk and the final run record. |
| Medium | [Shared registration](../KoreCommon/skill_registration.py#L104) raises `NameError` for `service` after the final failed attempt. A simulated offline registration reproduced it. The outer refresh loop continues but logs the wrong reason. | Use the validated service from the registration payload and chain the last transport error. Test retries with an unavailable agent. |
| Medium | [KoreCron](../KoreCron/main.py#L219) records a trigger's last run before [dispatch](../KoreCron/main.py#L181) can reject it as already running. The scheduler ignores the rejection. For a daily trigger this can consume the day's slot. | Define whether overlapping runs should be skipped or deferred. Record a skip explicitly or advance the schedule after accepting the run. Test an overlap and a restart during dispatch. |

## 2. Performance and organisation

| Area | Evidence | Suggested change |
|---|---|---|
| Shared skill execution | [The async adapter](../KoreCommon/skill_service.py#L39) calls synchronous handlers on its event loop before checking for an awaitable. A synchronous 200 ms test handler delayed a 10 ms timer to 201 ms. [KoreGraph book import](../KoreData/KoreGraph/app/server.py#L314) performs blocking HTTP reads with 30-second timeouts. | Await coroutine handlers directly and move blocking handlers to a bounded worker pool. Verify that a second request can return while a slow skill runs. Check database connection ownership when moving work to threads. |
| KoreCode | [Rebuild](../KoreCode/app/workspace_artifacts.py#L21) runs [two menu traversals](../KoreCode/app/workspace_menu.py#L142) and [one index traversal](../KoreCode/app/workspace_index.py#L379). All sort the entire tree before exclusion. Both builders parse Python. The index reads bytes before checking size. On this checkout, one sorted traversal enumerated 17,750 entries in 175 ms. Pruning the same excluded folders during an unsorted walk enumerated 2,938 in 25 ms. These are traversal measurements only. | Prune before descending, sort retained entries, check file size first and share one parsed inventory. Compare menu and symbol results on the same fixture. Share the identical signature formatter at menu line 263 and index line 681. |
| Persistent tasks | [TaskStore](../KoreAgent/app/persistent_tasks.py#L276) returns every task body for the list and every event for detail. [The UI](../KoreUI/KoreAgent/ui/tasks.js#L362) fetches and stringifies that data every two seconds, even for completed tasks. Its busy flag covers mutations, leaving room for overlapping reads. | Use summary rows, a stable sequence cursor for new events, a single in-flight refresh and slower or suspended polling when hidden or terminal. Keep full history accessible. |
| Agent design | [agent_step](../KoreAgent/app/api/routes_tasks.py#L115) spans 510 lines in a route module. It builds prompts, calls the model, writes a turn, validates output and conducts reviews. [TaskStore._execute](../KoreAgent/app/persistent_tasks.py#L455) also applies retry, verification and completion rules. | Keep HTTP binding in the routes module. Give one task execution module responsibility for decision rules and one storage layer responsibility for atomic state changes. Test recovery and budget boundaries before moving code. |
| Test dashboards | [KoreTest2](../KoreTest2/service.py#L454) loads every result column and build before limiting display to ten builds. [KoreUnitTest](../KoreUnitTest/service.py#L163) reads all historical results and constructs an unbounded grid. Both UIs refresh every five seconds. | Select visible build IDs first, fetch only ID, status and finish time for those builds, and paginate older runs. Load output on the detail page. |
| Supervisor | [The source watcher](../KoreStack/main.py#L725) walks service folders every two seconds and compares only paths still present. Deleted modules disappear without a change notification. Shared modules outside service roots have no owner in this mapping. | Compare both added and removed paths, define ownership for shared code, and consider a filesystem watcher with a polling fallback. Test deletion and a shared helper edit. |
| KoreAgentNetwork | [Network execution](../KoreAgentNetwork/app/runtime.py#L618) builds an unused node map on every run. [Listing](../KoreAgentNetwork/app/store.py#L333) parses every network file. | Remove the unused map. Measure list latency on a representative collection before adding a cache. |
| KoreData | [RAG UI](../KoreData/KoreRAG/app/endpoint_ui.py#L634) and [API](../KoreData/KoreRAG/app/endpoint_api.py#L433) contain identical reset helpers. The gateway already [runs independent searches concurrently](../KoreData/KoreDataGateway/app/gateway_search.py#L295). | Share the reset operation with a parity test. Preserve concurrent search and per-domain error reporting. |

## 3. Code with no identified caller

These are removal or consolidation candidates within the checked repository. External scripts and dynamic imports can still call public functions. Verify each group independently.

| Candidate | What is active instead or what to check |
|---|---|
| [KoreAgent webpage utilities](../KoreAgent/app/utils/webpage_utils.py) | No import found. [KoreLiveWeb](../KoreLiveWeb/app/web_fetch.py#L54) uses its own module. Five matching extraction helpers contain identical statement bodies, including the 70-line structured extractor. Keep the LiveWeb behaviour covered before retiring the Agent copy. |
| [stop_state.py](../KoreAgent/app/agent/orchestration/stop_state.py) and [history.py](../KoreAgent/app/agent/orchestration/history.py) | No internal imports found. [engine.py](../KoreAgent/app/agent/orchestration/engine.py#L103) owns separate stop events and its own ConversationHistory. Avoid two independent cancellation registries. Test session-specific cancellation before consolidating. |
| [Local Ollama process parser](../KoreAgent/app/llm_client_ollama.py#L368) | The public function always uses HTTP. This unused 35-line branch references missing subprocess and Windows helpers. All eight Ollama process tests passed, including the HTTP preference test. Remove the stale branch if CLI fallback is no longer supported. |
| [KoreCode payload helpers](../KoreCode/app/workspace_service.py#L672) | No callers found for read_file_payload, context_payload or python_function_payload. [Routes](../KoreCode/app/routes_workspace.py#L57) and [server callbacks](../KoreCode/app/server.py#L700) implement the same operations separately. Use one tested implementation and explicit dependencies in place of [globals injection](../KoreCode/app/server.py#L309). |
| [Graph batch extractor](../KoreAgent/app/agent/tool_runtime/guards.py#L56) | No runtime caller found. A [stale regression](../Data/datacontrol/koreunittest/tests/KoreAgent/test_regressions.py#L69) expects a predecessor in tool_loop. Decide whether this behaviour should be restored before deleting it. |
| [KoreDocs compounding schedule](../KoreDocs/app/documents/koresheet/document_ops.py#L452) | [Tool guidance](../KoreDocs/app/mcp/tools_common.py#L370) recommends koredocs_sheet_compounding_schedule_create, which has no registered handler or manifest entry. Either expose and test it or remove the recommendation and unused builder. |
| Smaller Python candidates | [Queue](../KoreAgent/app/execution_queue.py#L245) get_active_for_session and merge_active_metadata, [KoreComms client](../KoreComms/app/kc_client.py#L254) get_input_history and create_event, [KoreComms database](../KoreComms/app/database.py#L311) config_get and config_set, [gateway](../KoreData/KoreDataGateway/app/server.py#L300) _wait_for, _svc_status and _normalise_graph_query_literal. [Feed date filtering](../KoreData/KoreFeed/app/endpoint_ui.py#L150) has no caller and the search handler already forwards the dates. |
| Browser candidates | [KoreAgent app.js](../KoreUI/KoreAgent/ui/app.js#L412) _renderTimelineQueue, _scheduleTimelineRefresh, _setChatMessageMeta and _pollKcReply. [KoreCode chat.js](../KoreUI/KoreCode/static/code/js/chat.js#L633) _resetConversationState and _appendLivePre. Verify chat, queue and log rendering after removal. |

Do not automatically delete names based on import counts. HTTP handlers, HTML parser callbacks, debugger hooks, registered skills and immediately invoked JavaScript functions have implicit callers. The runtime flag imports in engine.py are consumed through that module. The diagnostic scripts inspect_tools.py and system_check.py are standalone commands.

## 4. Regression coverage and verification

The [test loader](../KoreUnitTest/service.py#L49) discovers files under the configured data root. The repository has 69 test files and the active directory has 43. After normalising line endings and UTF-8 BOMs, 31 match, 12 differ and 26 exist only in the repository. The active directory has no additional test files. Both copies of [test_regressions.py](../Data/datacontrol/koreunittest/tests/KoreAgent/test_regressions.py#L25) fail during import of the old datasets module, before any of their 57 test methods run. Several following imports also refer to retired module names.

Choose one versioned source for suite regression tests and keep local additions separate. Compare the differing files before synchronising. Port the old test imports and assertions to current modules, then require discovery and a nonzero run count in CI. Add a registered-tool smoke test with temporary storage.

### Scope and limits

Reviewed the tracked tree across KoreStack and its services. Scanned 402 Python files, including 82 under Data, and searched references across 81 JavaScript files, 69 HTML templates and configuration assets. Compared syntax trees for duplicate function bodies. Ruff reported 10 undefined-name locations, 21 unused imports, 10 unused locals and one repeated import outside Data. These are leads, not 42 confirmed bugs.

Focused probes used in-memory SQLite, a simulated registration outage, a temporary script descriptor, a table builder and an asynchronous scheduling check. No production data was modified. The full live integration suite, third-party callers and production load were outside this review.

### Test inventory differences

Compared with `C:/Util/KoreStackData/datacontrol/koreunittest/tests` on the review date.


#### Repository only

- [KoreAgent/test_deterministic_microtasks.py](../Data/datacontrol/koreunittest/tests/KoreAgent/test_deterministic_microtasks.py)
- [KoreAgent/test_full_text_workflow.py](../Data/datacontrol/koreunittest/tests/KoreAgent/test_full_text_workflow.py)
- [KoreAgent/test_path_traversal_prompt.py](../Data/datacontrol/koreunittest/tests/KoreAgent/test_path_traversal_prompt.py)
- [KoreAgent/test_routes_sessions.py](../Data/datacontrol/koreunittest/tests/KoreAgent/test_routes_sessions.py)
- [KoreAgent/test_runtime_reliability.py](../Data/datacontrol/koreunittest/tests/KoreAgent/test_runtime_reliability.py)
- [KoreAgent/test_work_packet_contract.py](../Data/datacontrol/koreunittest/tests/KoreAgent/test_work_packet_contract.py)
- [KoreCron/test_api.py](../Data/datacontrol/koreunittest/tests/KoreCron/test_api.py)
- [KoreData/test_deagel_ingest.py](../Data/datacontrol/koreunittest/tests/KoreData/test_deagel_ingest.py)
- [KoreData/test_feed_incoming_entries.py](../Data/datacontrol/koreunittest/tests/KoreData/test_feed_incoming_entries.py)
- [KoreData/test_gateway_startup.py](../Data/datacontrol/koreunittest/tests/KoreData/test_gateway_startup.py)
- [KoreData/test_graph_migrations.py](../Data/datacontrol/koreunittest/tests/KoreData/test_graph_migrations.py)
- [KoreData/test_korelibrary_cors.py](../Data/datacontrol/koreunittest/tests/KoreData/test_korelibrary_cors.py)
- [KoreData/test_koretex.py](../Data/datacontrol/koreunittest/tests/KoreData/test_koretex.py)
- [KoreData/test_reference_migrations.py](../Data/datacontrol/koreunittest/tests/KoreData/test_reference_migrations.py)
- [KoreData/test_uptime.py](../Data/datacontrol/koreunittest/tests/KoreData/test_uptime.py)
- [KoreDocs/test_agent_proposals.py](../Data/datacontrol/koreunittest/tests/KoreDocs/test_agent_proposals.py)
- [KoreDocs/test_korefile_copy_ops.py](../Data/datacontrol/koreunittest/tests/KoreDocs/test_korefile_copy_ops.py)
- [KoreDocs/test_mcp_revision_guards.py](../Data/datacontrol/koreunittest/tests/KoreDocs/test_mcp_revision_guards.py)
- [KoreLiveWeb/test_web_fetch_result.py](../Data/datacontrol/koreunittest/tests/KoreLiveWeb/test_web_fetch_result.py)
- [KoreStack/test_backup_restore.py](../Data/datacontrol/koreunittest/tests/KoreStack/test_backup_restore.py)
- [KoreStack/test_dashboard_snapshot.py](../Data/datacontrol/koreunittest/tests/KoreStack/test_dashboard_snapshot.py)
- [KoreStack/test_health_readiness.py](../Data/datacontrol/koreunittest/tests/KoreStack/test_health_readiness.py)
- [KoreStack/test_koreagent_bind_defaults.py](../Data/datacontrol/koreunittest/tests/KoreStack/test_koreagent_bind_defaults.py)
- [KoreStack/test_service_contracts.py](../Data/datacontrol/koreunittest/tests/KoreStack/test_service_contracts.py)
- [KoreStack/test_sqlite_migrations.py](../Data/datacontrol/koreunittest/tests/KoreStack/test_sqlite_migrations.py)
- [KoreStack/test_ui_icons.py](../Data/datacontrol/koreunittest/tests/KoreStack/test_ui_icons.py)

#### Different contents

- [KoreAgent/test_delivery_publication.py](../Data/datacontrol/koreunittest/tests/KoreAgent/test_delivery_publication.py)
- [KoreAgent/test_persistent_tasks.py](../Data/datacontrol/koreunittest/tests/KoreAgent/test_persistent_tasks.py)
- [KoreAgent/test_regressions.py](../Data/datacontrol/koreunittest/tests/KoreAgent/test_regressions.py)
- [KoreAgentNetwork/test_store_runtime.py](../Data/datacontrol/koreunittest/tests/KoreAgentNetwork/test_store_runtime.py)
- [KoreComms/test_korecomms_email_threads.py](../Data/datacontrol/koreunittest/tests/KoreComms/test_korecomms_email_threads.py)
- [KoreData/test_import_worker.py](../Data/datacontrol/koreunittest/tests/KoreData/test_import_worker.py)
- [KoreData/test_kiwix_importer.py](../Data/datacontrol/koreunittest/tests/KoreData/test_kiwix_importer.py)
- [KoreData/test_saved_search_fields.py](../Data/datacontrol/koreunittest/tests/KoreData/test_saved_search_fields.py)
- [KoreData/test_server_artifact_refs.py](../Data/datacontrol/koreunittest/tests/KoreData/test_server_artifact_refs.py)
- [KoreDocs/test_korefile_metadata.py](../Data/datacontrol/koreunittest/tests/KoreDocs/test_korefile_metadata.py)
- [KoreStack/test_ollama_control.py](../Data/datacontrol/koreunittest/tests/KoreStack/test_ollama_control.py)
- [KoreTest2/test_service.py](../Data/datacontrol/koreunittest/tests/KoreTest2/test_service.py)
