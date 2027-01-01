# KoreAgent shadow routing

This is an opt-in experiment to measure whether a decision model can suggest a smaller tool catalogue while retaining the capabilities a task needs. The ordinary planner still chooses every tool and argument. Its completion review, permissions, answer and token accounting stay in force. There is no live routing switch.

## Running a trial

1. Enter `/shadow on` as a separate message in the chat to assess. The command is also in `/help` and web autocomplete.
2. Send ordinary prompts. Include direct answers, explicit retrieval, requests with no subsystem names, multi-step tasks, quoted instructions, negative instructions and follow-ups.
3. Use `/shadow status` or `/shadow` for the last comparison, including percentages and exact tool names. An answer can arrive before its observation finishes. Look for `[routing]` lines followed by a machine-readable `[shadow]` line. The matching KoreLLM job begins with `Shadow routing v2 planner`.
4. Use `/shadow off` to forget this chat's counters. Deleting the chat or restarting KoreAgent also resets the trial. Existing logs retain their normal retention rules. An admitted inference can finish after switch-off but its result will no longer update the chat.

The switch is process-local and defaults to off. It applies to runs sharing the same session key. Web chats use their public chat name while the engine can use an internal KoreChat conversation ID. See `capture_shadow` for that translation. Repeated activation preserves counters. No trial files, conversation messages, Working Data entries or database tables are created by the observer.

## Where to make changes

| File | Responsibility |
| --- | --- |
| `__init__.py` | Command, session lifetime, immutable input snapshot, background admission and log reporting |
| `assessment.py` | Environment text, independent intent questions, registered skill grouping and score comparison |
| `transport.py` | Cached inventory request and low-priority KoreLLM decision call |
| `../../../../KoreData/KoreDataGateway/app/coverage.py` | Aggregate counts from cached service cards. No table scans or content samples |
| `../orchestration/engine.py` | Calls at input capture, planner return, cancellation and run completion |
| `../../input_layer/slash_commands.py`, `../../sessions/service.py` | Registration and chat deletion hooks |
| `../../../../KoreUI/KoreAgent/ui/app.js` | Command name for tab completion |
| `../../../../Data/datacontrol/koreunittest/tests/KoreAgent/test_shadow_routing.py` | Offline tests with simulated model and tool calls |

Keep experiment logic inside this package. In particular, the planner and execution loop should never read the trial's scores. To change the experiment, version the report and KoreLLM job together so different question sets remain distinguishable.

## What is measured

The regular planner uses compact signatures in its input and an allowed-name enum in its response schema. The enum constrains the initial shortlist to at most eight names. It does not call any function. See `../orchestration/selection.py` for the separate execution step that filters system schemas, retains discovery and readers, and restores broader access after discovery or a failed review. The run log lists the actual offered schemas and changes by round. Use the KoreLLM call ID for full requests and responses.

Version 2 adds `category_tools` to the comparison. Each percentage applies to the group, never to each tool individually. A tool can be useful as an intermediate operation without being predictable from the original prompt. In particular, reading Working Data can follow a search. Check the actual successful calls and the final outcome before judging the classifier.

The observer serialises the original request, recent history, summary, Working Data inventory and whether scheduled delivery is configured before interpretation. Only the registered catalogue available to that turn supplies skills. New skill names receive a question from their metadata. The provider allows 64 questions including three research intent questions. Skills beyond that limit are unscored. Skill IDs identify registered functions, never user intent.

When the foreground task ends, a single background worker fetches aggregate counts from `GET /api/coverage` if local research is available. These counts can be slightly newer than the original request. Zero means an empty source. An absent count means unknown. An unavailable gateway leaves the static description intact. The decision model receives the snapshot and questions, never this turn's plan, tool output, final answer or success flag. The extra inference is subject to normal KoreLLM request logging.

KoreLLM serialises inference. Priority 4 with a two-second queue wait limits contention. The spare-capacity flag is only valid for chat. A running decision may still occupy the GPU or cause model swaps. Busy workers and stopped runs are skipped. No retry queue exists. A run that exits before result handling produces no comparison. A transport timeout or malformed answer produces a failed observation. Process termination can discard pending work.

## Interpreting a report

- Match `planner_id` and `decision_id` to KoreLLM activity. Planner metrics cover initial interpretation only. Decision seconds include the HTTP round trip and queue wait, excluding the inventory lookup. These calls perform different tasks.
- `scores` preserves raw noul values. The 0.5 threshold only labels families for analysis. Factual research, current information and external research are intent signals and do not activate tools.
- `planned` is the original proposal. `attempted` includes errors and repeats. `successful` counts non-error tool results, which may still be empty or irrelevant. `run_success` describes the whole run. Separate unsuccessful runs during analysis.
- `missed` and `planner_missed` compare each proposal to unique successfully used families for this turn. `unused` means selected but unobserved. The executing planner influences observed usage, so these are disagreement measures. Review the user's goal and result before labelling a mistake.
- `candidate_tools` counts all functions in the suggested families. Compare with `catalogue_size` and `initially_exposed`. These estimates do not account for mandatory tools or prove token savings. Unknown skill question IDs are local to a report. See `other_skills` for their meaning.
- Keep the existing planner authoritative until a separate evaluation shows reliable recall on varied prompts, especially implicit factual research, plus acceptable latency under load. No score constitutes permission to perform an action.

## Offline verification from repository root

```powershell
$env:KORESTACK_ROOT = (Get-Location).Path
.\.venv\Scripts\python.exe -m unittest Data/datacontrol/koreunittest/tests/KoreAgent/test_shadow_routing.py
```
