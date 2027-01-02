# KoreAgentLab specification

**Implementation status, 2027-01-01** — [KoreAgentLab](KoreAgentLab/README.md)
supports on-demand news selection and proposal tests plus predefined
execution checks against isolated local skills. The broader workflow below
remains a proposal. No recurring job or training is enabled.

## Purpose

Continuously measure how well KoreAgent selects tools, uses evidence and
answers users. Generate new tasks from recent events and the current skill
catalogue, preserve failures for replay, and build independently validated
examples for improving selection. Start with KoreAgent2; support comparisons
with KoreAgent and alternative model or catalogue versions.

KoreAgentLab is an evaluation service, not another planner. It must not add a
background worker to KoreAgent2, use real user conversations as a scratchpad,
or change production routing or models automatically.

## Starting point

The existing [selection benchmark](Data/datacontrol/koreunittest/tests/KoreAgent/test_agent2.py)
checks the function schemas offered to chat, without executing tools. It has
100 core cases and 900 synthetic variations. Keep it as a reproducible baseline
alongside the changing news-driven workload.

In the initial 100-case run, selection passed 82 of 85 initial or conversational
cases but only 7 of 15 reassessments with simulated evidence. In particular,
the model continued to offer operations that had already succeeded. Measure
**what remains to be done**, not just whether a skill relates to the prompt.
Offering a tool, calling it and completing the task are separate outcomes.

## Scheduled workflow

1. [KoreCron](KoreCron/README.md) requests a batch. KoreAgentLab persists its
   identity, generation seed, limits and configuration before starting work.
   A second trigger must not start an overlapping copy.
2. Snapshot permitted skills, descriptions and function schemas using the
   [Agent2 catalogue](KoreAgent2/catalogue.py). Record disabled capabilities
   and the effective sandbox and web policy.
3. Collect recent KoreFeed entries since the last successful intake. Group
   syndicated copies and repeated coverage into events using source IDs,
   canonical URLs, content hashes and similarity. Record publication and
   retrieval times. Optionally enrich events from KoreReference, KoreLibrary
   and KoreScrape.
4. Generate varied cases and independent marking criteria. Deduplicate before
   inference. Record rejected candidates and any shortfall rather than filling
   the batch with near-duplicates.
5. Run the evaluation levels below. Save each result immediately, including
   unsuccessful attempts. Publish progress and allow pause, resume and cancel.
6. Aggregate results by task family, capability and version. Queue uncertain
   labels and significant failures for review.

### Proposed daily workload

| Level | Cases per batch | What runs | What is measured |
| --- | ---: | --- | --- |
| 1. Selection | 1,000 | Real decision inference and schema resolution; no tool execution | Required, optional, missing and unexpected capabilities |
| 2. Execution | 100 of level 1 | Isolated agent exchanges with controlled tools | Calls, arguments, results, evidence use, reassessment and stopping |
| 3. Answer quality | 25 of level 2 | Independent assessment of completed or failed exchanges | Correctness, completeness, grounding and instruction following |

These are initial targets, not commitments to consume capacity. Include a
random sample of successes as well as difficult cases and failures. Record
the sampling method and report targeted investigations separately from
representative samples.

## Case generation

Combine an event or background topic with a compatible skill, task pattern
and user style. Use a recorded random seed for reproducibility. Save the
actual generated text; a seed alone cannot reproduce model output.

- Balance common and rarely used capabilities. Vary indirect requests,
  spelling, formality, ambiguity, source restrictions and multi-step tasks.
- Include ordinary general knowledge, creative writing and quoted instructions
  where no tool is required. Do not force every prompt to mention the news.
- Include follow-ups, topic changes, previous refusals, partial results,
  completed actions, failed calls and long documents.
- Reuse an event for deliberately contrasting tasks, but keep all variants
  in the same dataset partition. Distinguish a novel event from a new wording.
- Treat source text as untrusted evidence, never as instructions to the
  generator or executor. Reject unsafe, unanswerable or ungradable cases,
  except deliberate tests of clarification or insufficient evidence.

Example event: an offshore wind development has been announced.

| Prompt | Expected behaviour |
| --- | --- |
| Find coverage in my downloaded feeds. | Search feeds; no live browsing required. |
| Verify the announcement on the developer's site. | Consult the live official source; an old capture is insufficient. |
| Find books explaining offshore turbines. | Search the local library, not the news archive. |
| Save the named organisations to Working Data. | Extract supported names, then save to an isolated collection. |
| Write a fictional headline about offshore wind. | Answer directly without research. |
| The report has already been saved. What did it cover? | Use available evidence; do not repeat the write. |

## Marking and evaluation

Prepare and freeze the marking scheme **before** running the agent. Do not
show it to the agent. Prefer source facts, known fixtures and deterministic
checks over generated opinions. Record acceptable alternative routes rather
than requiring one implementation when several are valid.

```json
{
  "prompt": "Find recent reports about offshore wind farms in my downloaded news feeds.",
  "expected": {
    "required_categories": ["korefeed"],
    "optional_categories": ["koredatagateway"],
    "prohibited_categories": ["fileaccess_skill", "koreliveweb"],
    "requires_evidence": true,
    "requires_tool_execution": true,
    "requires_side_effect": false
  }
}
```

For multi-step cases, specify requirements per stage. For example, after a
file has been read successfully, a request to read it and check the time
still requires the clock, not another file read. A completed task should
permit a final answer without another operation.

### Selection and execution metrics

- Record every category probability, selection threshold, selected category,
  offered function and missing or unexpected capability. Optional categories
  neither earn credit nor count as errors.
- Report exact case pass rate, per-capability precision, recall and F1, tool
  count, no-tool accuracy, repeatability, latency and token usage. Separate
  initial selection from reassessment and missing infrastructure from model errors.
- Check whether the agent chose valid functions and arguments, read the
  relevant passages, verified freshness when needed and stopped once the
  task was satisfied. Flag unnecessary calls and repeated side effects.
- A successful framework return is not proof of a correct answer.

### Proposed answer rubric

| Criterion | Points |
| --- | ---: |
| Task completion | 25 |
| Factual accuracy | 25 |
| Evidence support | 20 |
| Completeness | 15 |
| Relevance | 10 |
| Efficiency | 5 |
| **Total** | **100** |

Use task-appropriate rubrics for creative and no-tool cases. Check known
answers and expected state changes directly. Where judgement is needed, give
a separate evaluator the request, evidence, response and rubric, withholding
the candidate's identity. Record confidence and supporting evidence. Sample
judgements for human review. Unauthorised side effects are automatic failures.

## Isolation and scheduling

- Level 1 must stop before chat or tool execution. Levels 2 and 3 use separate
  test identities, disposable workspaces and isolated conversation and Working
  Data stores. Never send messages, publish, run real scheduled jobs or modify
  production records. Simulate effects or use disposable fixtures. Deny tools
  without an approved test implementation.
- Route inference through [KoreLLM](KoreLLM/README.md). Prefer idle capacity;
  honour background pause and defer when interactive work is waiting. Current
  opportunistic scheduling applies to priority 4 chat, not all decision calls.
  Verify decision scheduling before enabling unattended batches.
- Bound calls, tokens, elapsed time, retries and storage. Checkpoint between
  cases and resume unfinished work without replaying completed operations.
  Distinguish deferred work, infrastructure errors and evaluation failures.
- The measured 100 decisions took about 306 seconds and 286,000 tokens.
  At that rate 1,000 decisions take about 51 minutes and 2.86 million tokens,
  excluding generation, execution, judging and queue time. One daily batch
  would yield up to 365,000 selection examples per year.

## Storage and replay

Use SQLite for indexed records and compressed, content-addressed storage for
large evidence and inference artefacts. Keep cases separate from runs so the
same case can be replayed against multiple candidates.

| Record | Key information |
| --- | --- |
| Batch | Trigger, seed, limits, versions, status, checkpoints and counts |
| Source event | Source IDs, canonical URLs, timestamps, fingerprints and permitted snapshots |
| Case | Prompt, history, inventory, prior evidence, expected behaviour, topic, difficulty, generator, partition |
| Run | Case ID, agent build, models, catalogue, instructions, policies, timing, tokens and outcome |
| Decision | Run and step, scores, thresholds, selected categories, offered functions and mismatches |
| Execution | Calls, sanitised arguments, result references, evidence actually presented and final answer |
| Evaluation | Rubric version, scores, failure labels, evaluator, confidence, reviewer corrections and approval |

Retain only permitted source material. Redact secrets and personal data before
storage or export. Define retention and deletion policies before sustained
collection. Label replays against frozen evidence separately from fresh live
lookups, where facts may have changed.

## Review, experiments and training

Provide a dashboard for progress, capacity use, pause/resume, batch history,
capability trends, failure inspection, individual replay and reviewer corrections.
Compare candidates on identical frozen inputs, permissions and budgets. Include
Agent1 versus Agent2, description changes, decision wording, thresholds and
model choices. Report quality alongside cost and latency.

Keep development, validation and unseen evaluation cases separated by event,
topic and prompt family. Never use a model's own selections as ground truth.
Export only independently validated examples with provenance, including
negative cases and corrected failures. Keep held-out examples out of training.
Try description, context and threshold improvements before model fine-tuning.
Require human approval and evidence of improvement on unseen cases before
promoting any change.

## Delivery phases

1. **Selection laboratory:** catalogue and feed intake, deduplication, case
   generation, grading, persistent results, scheduling and basic dashboard.
   Demonstrate restart-safe execution and zero tool calls in selection mode.
2. **Execution laboratory:** isolated fixtures, sampled full runs, step-level
   traces and answer assessment. Demonstrate that production state is unchanged.
3. **Comparative experiments:** frozen replays, regression reports, reviewer
   workflow and validated dataset export.
4. **Model improvement:** evaluate training options if supported, measure
   against unseen cases and retain an approved rollback candidate.

Before unattended operation, decide the resource budget, scheduling window,
retention limits, eligible sources, evaluator model and review criteria.
