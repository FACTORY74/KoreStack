# KoreStack improvement queue

## Review: 13 December 2026 - conversations, prompts and persistent tasks

Continue with structured conversation memory, then evidence-based
exploration. Fix orchestration problems before spending more
tokens or changing models. For each item, implement the change, review it,
run a focused regression test and remove the item once verified.

The review ran 182 tests across nine suites. All passed, but isolated
reproductions exposed gaps in coverage. Use temporary stores, synthetic
mail and mock providers for regressions; do not send real messages.

## 2. Structured conversation memory

- [ ] **C1 - High: Assemble four distinct layers of context.** The current
  message defines the request. Recent dialogue resolves follow-ups. Durable
  conversation memory holds established facts, preferences, decisions,
  commitments and open questions. Working Data holds documents, calculations,
  retrieved records and evidence. Extend existing summaries and Working Data
  rather than creating another memory service.
- [ ] **C2 - High: Let newer instructions supersede older ones.** Track the
  source message for each decision, distinguish proposed actions from delivered
  results and retire replaced constraints without deleting the transcript.
  Do not treat historical requests or quoted text as fresh instructions.
- [ ] **C3 - High: Retain important context across long threads.** Recent
  history currently includes up to eight messages of 2,000 characters each,
  supplemented by summaries. Budget context by relevance and available tokens.
  Verify continuity after compaction, restart and a long intervening exchange,
  without carrying information into unrelated conversations.

**Acceptance scenario:** Ask for ten interesting AI articles, then restrict
them to European companies, exclude financial announcements, change the count
to five and finally ask for delivery every Friday. The final turn should
understand the following state without resubmitting the earlier requests:

```json
{
  "objective": "Produce an AI news digest",
  "article_count": 5,
  "geography": "Europe",
  "exclusions": ["Financial announcements"],
  "requested_frequency": "Weekly on Friday",
  "outstanding_action": "Arrange recurring delivery"
}
```

Do not claim that recurring delivery is configured until it has been verified.

Starting points: [conversation input](KoreAgent/app/input_layer/koreconv_input.py),
[conversation state](KoreAgent/app/conversation_state.py) and
[orchestration](KoreAgent/app/agent/orchestration/engine.py).

## 3. Differentiate persistent tasks from ordinary prompts

| Capability | Regular prompt | Persistent task |
| --- | --- | --- |
| Purpose | Answer the current request | Achieve a verified outcome |
| Planning | Lightweight | Durable, revisable plan |
| Tool use | Immediate | Multiple resumable work cycles |
| Alternatives | When necessary | Required for exploratory work |
| Failure | Recover or explain | Diagnose, adapt and try another method |
| Evidence | Current conversation | Persistent evidence register |
| Verification | Check the response | Check explicit acceptance criteria |
| Completion | Useful answer | Verified deliverable |
| Continuation | User-driven | Autonomous within configured limits |

Keep direct and routine work efficient. For exploratory work, Python should
manage phases, budgets and evidence; the model should judge alternatives,
interpret findings and synthesise results.

- [ ] **P1 - Critical: Enforce phase boundaries.** Permit only the fields and
  transitions valid for planning, branch testing, selection, execution and
  review, including blocked and repaired checkpoints. Reproduced: a planning
  checkpoint containing a selection decision skipped both branches. Reject it
  without modifying the last valid state.
- [ ] **P2 - Critical: Verify exploration evidence.** Resolve evidence against
  actual tool executions, retrieved records or saved files from the relevant
  run and branch. Reject invented, missing or unrelated references. A written
  description of an experiment is not proof it ran.
- [ ] **P3 - High: Require materially different approaches.** Compare methods,
  sources, tools, hypotheses and success measures, not just approach names.
  Test that paraphrasing one method does not qualify as a second experiment.
- [ ] **P4 - High: Reject unsuccessful selections.** Reproduced: the validator
  chose a rejected branch after all branches failed. Compare verified results
  against the original criteria. If none is viable, propose a different
  experiment within budget or explain the blocker. Never force a false winner.
- [ ] **P5 - High: Replan when work stalls.** Detect recurring failure causes
  and lack of measurable progress. Change the method, source or tool, record
  the reason and retain successful work. Avoid repeating the same prompt with
  a larger tool allowance.
- [ ] **P6 - High: Persist an evidence register.** Record findings, source IDs,
  tool results, artifacts, unsuccessful attempts and the criteria they support
  independently of model prose. Make selected evidence available to execution
  and review while keeping exploratory branches independent. Check resume and
  retry-from-start isolation.
- [ ] **P7 - High: Offer user-controlled exploration.** Add Automatic, Direct,
  Thorough and Investigative modes. Explain how they affect strategy selection,
  branch requirements and budgets. Preserve the choice on retry from start.
  Keep routine batch and monitoring tasks free of unnecessary exploration.
- [ ] **P8 - High: Recover per batch item.** Track attempts, errors and evidence
  per source ID. Move repeatedly failing items aside so later records progress.
  Retry within limits and report unresolved items against the original criteria.
  Verify partial success survives a restart without repeating completed work.
- [ ] **P9 - Medium: Allocate effort by progress.** Track useful results per
  branch, time, tokens and tool rounds. Stop unproductive approaches early,
  reserve capacity for verification and respect overall limits. Count repair
  and review calls as well as ordinary work.
- [ ] **P10 - Medium: Explain progress in the task inspector.** Show the active
  phase, methods tried, evidence, failed approaches, selection rationale,
  outstanding criteria, remaining budget and next action.

Starting points: [task execution](KoreAgent/app/task_execution.py),
[persistent state](KoreAgent/app/persistent_tasks.py) and
[task inspector](KoreUI/KoreAgent/ui/tasks.js).

### End-to-end acceptance scenario: AINews

- [ ] **P11 - Prove the difference with a thorough digest task.** Use the
  same saved search and original pass/fail criteria for repeatable comparisons
  with a regular prompt. Test the following stages:
  1. Discover the available article population, not just the first page.
  2. Try relevance to AI, article quality and completeness, and novelty,
     significance and source diversity as distinct selection methods.
  3. Compare overlap, weak results and criteria fit. Select or combine methods
     based on measured evidence.
  4. Retrieve full articles, remove duplicates and replace inaccessible or
     inadequate candidates where possible.
  5. Produce the digest from verified article content.
  6. Read back the output. Require exactly ten distinct articles, ten valid
     source references, meaningful summaries and no placeholders or
     unsupported claims.
  7. Repair deficient items without repeating successful work. If fewer than
     ten qualifying articles exist, report the shortfall rather than inventing
     content or silently lowering the standard.

## 4. Ordinary prompt performance and reliability

- [ ] **R1 - Classify requests cheaply.** Distinguish conversation, follow-up,
  retrieval, calculation and action requests. Avoid unnecessary planning,
  model calls and tools for simple requests.
- [ ] **R2 - Select tools using relevant context.** Resolve references such as
  "those articles" and "the file you just created" to the correct collection
  or artifact without re-executing an old instruction.
- [ ] **R3 - Reduce system prompt size.** Include only relevant tool guidance,
  context and examples. Compare token use, latency and answer quality against
  the same prompts before and after the change.
- [ ] **R4 - Delegate deterministic operations to Python.** Use existing
  helpers for counting, sorting, filtering, iteration and validation. Keep
  model calls for work that needs judgement.
- [ ] **R5 - Make duplicate detection state-aware.** Build on the recent-call
  guard. Suppress redundant reads across mixed rounds while permitting reads
  after relevant changes, legitimate polling and retries of transient failures.
- [ ] **R6 - Repair malformed responses without replaying actions.** The
  conversation handler can retry the entire orchestration. Reuse successful
  tool results and repair only the response when possible. Verify a malformed
  final answer cannot cause a second write, publication or delivery.
- [ ] **R7 - Verify requested outputs.** Check file existence, record counts,
  required fields and requested formats before reporting success. Return a
  specific failure or correction when the output does not meet the request.

Starting points: [agent engine](KoreAgent/app/agent/orchestration/engine.py),
[tool loop](KoreAgent/app/agent/tool_runtime/loop.py) and
[conversation retries](KoreAgent/app/input_layer/koreconv_input.py).

## 5. Supporting services

- [ ] **S1 - KoreTest2:** Add multi-turn email and persistent-task outcome
  scenarios. Assert correct reply targets, remembered constraints, actual
  branch execution, recovery and deliverables, not just plausible response text.
- [ ] **S2 - KoreAgentNetwork:** Let tasks delegate repeatable processing to
  existing networks. Capture run IDs, outcomes and evidence so resumed tasks
  do not repeat successful stages.
- [ ] **S3 - KoreCron:** Schedule monitoring tasks for their next meaningful
  observation. Verify waiting does not consume model calls or work cycles.
- [ ] **S4 - KoreFeed:** Use stored article quality and extraction metadata
  when selecting research candidates. Distinguish searchable text quality
  from relevance, factual reliability and source diversity.
- [ ] **S5 - KoreDocs:** Expose structured document inspection for deliverable
  checks, including sections, links and content, rather than relying solely
  on a file path or an agent's description.
- [ ] **S6 - KoreUI:** Display active conversation memory, superseded decisions,
  unresolved commitments, task evidence and exploration outcomes. Distinguish
  proposed, drafted, delivered and verified work.

## 6. Measure improvement

- [ ] **M1 - Establish a repeatable baseline and comparison report.** Run the
  same fixtures, model, starting state and budgets before and after changes.
  Record build and execution mode. Report counts and denominators alongside
  rates, separating ordinary prompts from persistent tasks. Measure:
  - Percentage of incoming emails requiring a reply that were answered.
  - Accuracy of responses to the latest message and retention of earlier
    constraints, including changes of mind.
  - Duplicate deliveries, missed replies and agent errors sent externally.
  - Persistent tasks completed without user intervention.
  - Genuinely distinct approaches tested with verifiable evidence.
  - Successful recovery after an approach fails.
  - Tokens and elapsed time per successful outcome.
  - Deliverables passing independently measured acceptance criteria.
