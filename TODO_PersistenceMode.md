# KoreAgent Persistent Mode - Review and improvement plan

**Review date:** 22 December 2026  
**Status:** New worker and task interface implemented. See the [operating guide](KoreAgent/README.md#persistent-tasks). The findings below describe the previous implementation.

**Validation:** The offline replay used ten previously written AINews articles, a simulated interruption after four writes and a malformed worker checkpoint after the remaining six. The local digest assembled with ten distinct source URLs and no repeated writes. A separate synthetic digest exercised exactly 300 words per entry. These tests use scripted worker and reviewer responses, not a new live-model editorial run.

**Scope:** Monitoring uses change detection on scheduled polls. Network integration imports saved run evidence, links to the editor and exports a reviewable procedure, not an automatically deployed network. Live editorial quality and comparative model costs still need benchmarking.

KoreAgent has a sophisticated persistence mechanism, but the saved task history shows how much effort the agent can spend managing its own execution without delivering a verified result.

**The model should be responsible for intelligence. The software should be responsible for persistence.**

Keep the existing SQLite store, scheduling, task history, Working Data, batch queues, exploration and review mechanisms. Change the unit of progress from a successful conversation checkpoint to a verified piece of work.

## 1. What happened to the previous task?

The only retained persistent task asked KoreAgent to produce an HTML briefing from the AINews saved search. The final specification required ten distinct, relevant articles, each with an original 300-word summary, source link and publication date where available. If fewer than ten articles were readable, the agent was to report the shortfall rather than pad the digest.

| Run | Reported model tokens | Outcome | Last recorded problem |
| --- | ---: | --- | --- |
| 1 | 2,388,624 | Failed | Exhausted the token budget after useful retrieval work |
| 2 | 737,245 | Blocked | Malformed checkpoint JSON and unsuccessful recovery |
| 3 | 201,891 | Blocked | Claimed completion during the mandatory organisation phase |
| **Total** | **3,327,760** | **No accepted deliverable** | |

Run 3 spent four cycles on organisation without establishing a valid plan. It used 196,349 input tokens and 5,542 output tokens. Approximately 97% of the reported usage was input. That warrants investigation, although it does not mean all that input was unnecessary.

These figures represent cumulative model accounting, not unique generated words or monetary cost. The records do not rule out partial files or other useful side effects. The requirements changed between runs, and the current execution code includes changes made after the last run. This is a failure case, not a measured success rate for the current implementation.

### Comparison with Daily News Email - Single Story

| Capability | Historical persistent task | KoreAgentNetwork |
| --- | --- | --- |
| Retrieval | Partial progress recorded | 35 reports retrieved |
| Deduplication | Unverified | 13 repeats removed |
| Editorial selection | Unverified | One unsuitable item rejected, 11 lower-ranked stories omitted |
| Article generation | Unverified | Ten articles completed |
| Formatted output | No accepted result | Completed |
| Delivery | Not requested | One confirmed delivery |
| Runtime | Multiple unsuccessful attempts | 27 minutes 36 seconds |

This is not a like-for-like benchmark. The network used approximate article lengths rather than an exact 300-word constraint. Its advantage was a clear division of responsibility: software controlled sequencing, saved outputs and eligibility for the next step. The model made editorial decisions and wrote articles.

## 2. Comparison with other long-running agents

| System | Relevant practice | What KoreAgent should adopt |
| --- | --- | --- |
| [OpenAI Codex Goals](https://developers.openai.com/cookbook/examples/codex/using_goals_in_codex) | Attach an outcome, constraints and evidence requirements to an ongoing conversation. | Let users delegate work directly from chat without reconstructing the brief. |
| [Anthropic long-running agent harnesses](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents) | Separate initial setup from bounded work sessions. Leave testable results for the next session. | Make the handover depend on saved work and checks rather than conversation recall. |
| [GitHub Copilot cloud agent](https://docs.github.com/copilot/concepts/agents/coding-agent) | Expose session progress, allow steering and return inspectable changes. | Let users review partial outputs, correct direction and distinguish work performed from work accepted. |
| [LangGraph durable execution](https://docs.langchain.com/oss/python/langgraph/functional-api) | Restore completed operations from checkpoints and design external actions for safe replay. | Save operation results individually and reconcile uncertain writes or deliveries before retrying. |

## 3. Findings and recommendations

### A. Reduce administrative overhead

The [organisation prompt](KoreAgent/app/task_execution.py#L179) requires a planning-only cycle before useful work begins. The current strategies are direct, batch, research, investigate and monitor. Only research and investigate require two or three exploratory branches and a comparison. The UI and documentation should describe that distinction consistently.

The organisation example nevertheless shows research with two branches. Even a straightforward task needs a plan, success measures, tool strategy, Working Data strategy and quality review. When an [attempt record](KoreAgent/app/persistent_tasks.py#L104) is supplied, it requires at least two distinct alternatives and a selection rationale.

That detail can help diagnose a difficult problem. It adds little when writing article seven of ten.

- Give direct and batch work a short path to the first useful action.
- Let the application populate known IDs, dependencies, tool results, usage and progress.
- Ask for alternatives when choosing a strategy or responding to failure, not for every repeated operation.
- Use examples appropriate to the selected strategy.

A routine worker response could be as small as:

```json
{
    "status": "continue",
    "completed": "Written article 7",
    "output": "stories/007.html",
    "next": "Write article 8"
}
```

The application must verify the output rather than treating the response as proof.

### B. Preserve work independently of checkpoint JSON

The worker can retrieve data, transform it and write a file before producing an invalid response. The existing [checkpoint repair pass](KoreAgent/app/task_execution.py#L388) is helpful, but a failed summary should not make the status of successful operations uncertain.

Maintain a durable operation record keyed by task, run and logical work item. Record the intended action before execution and the observed result as soon as it completes.

| Operation | Status | Evidence |
| --- | --- | --- |
| Retrieve saved search | Complete | 35 saved records |
| Download source 01 | Complete | 4,218 characters |
| Download source 02 | Complete | 6,817 characters |
| Write article 01 | Complete | Verified file |
| Write article 02 | Interrupted | No verified output |

On restart, reconcile recorded results with actual outputs. Skip verified work and retry only unfinished items. For an uncertain external action such as sending an email, check the delivery receipt or provider status first. If the outcome cannot be established, request review instead of sending again.

### C. Verify the actual deliverable

The current [file inspector](KoreAgent/app/task_execution.py#L440) misinterprets some per-item requirements. A temporary HTML document containing ten separate 300-word paragraphs was tested against the saved task's criteria. The result was:

```text
out.html: measured 3011; required exactly 300 words
```

The inspector applied the requirement to the whole HTML file, including markup and headings. This was reproduced on the current code. It was not the recorded cause of run 3, which stopped during planning.

Represent measurable criteria as explicit checks with a scope, target and observed value. For the digest:

- [ ] The HTML document exists and has the required structure.
- [ ] It contains exactly ten articles.
- [ ] Each summary contains exactly 300 visible words, excluding title, metadata and markup.
- [ ] Each article has a source link and a date where available.
- [ ] The source URLs are distinct and the reports describe distinct stories.
- [ ] No placeholder or missing content remains.
- [ ] If fewer than ten articles are readable, report unavailable items and stop without padding.

Use code for counts, structure, references and file checks. Use model review for relevance, source grounding, originality and editorial quality. Distinct URLs alone do not establish distinct stories. Return failed checks to the worker so it can repair only affected items.

### D. Reduce context cost

[Turn preparation](KoreAgent/app/task_execution.py#L113) supplies recent plan revisions, attempts, exploration results and review findings. Measure the contribution of each context component before tuning it.

The normal working context should contain:

- The objective and persistent constraints.
- The current plan step and relevant Working Data references.
- The most recent verified result.
- Any unresolved problem or user instruction.

Keep full history available on demand. The database should remember everything; the model should see what it needs for the current decision.

### E. Detect stalls using measurable progress

[Checkpoint evaluation](KoreAgent/app/persistent_tasks.py#L213) considers repeated summaries, next actions and structured state changes. Rewording an unsuccessful strategy can look like movement without improving the deliverable.

Track records retrieved, outputs created or materially improved, checks passed, problems resolved and operations completed. For investigations, count new evidence that confirms or rules out a hypothesis.

Choose recovery according to the failure:

| Failure | Response |
| --- | --- |
| Invalid checkpoint | Repair or reconstruct state from recorded operations without repeating successful work. |
| Temporary dependency failure | Wait and retry with bounded backoff. |
| Failed acceptance check | Repair the affected item and retest it. |
| Missing information | Ask a specific question and wait. |
| Uncertain external action | Reconcile actual effects before another attempt. |
| Repeated lack of progress | Change strategy, narrow the problem or request direction. |
| Exhausted budget | Preserve progress and offer an explicit extension or stop. |

### F. Make pause and resume genuinely useful

An isolated test created a task with a one-minute limit, paused it, advanced the clock beyond the deadline and resumed it:

```text
Resume: pending
Next execution: failed
Reason: Cycle or elapsed time limit reached
```

The current [task lifecycle](KoreAgent/app/persistent_tasks.py#L498) uses elapsed time from run start. This is documented behaviour, but it makes a Friday pause and Monday resume impractical.

Separate active processing time, time awaiting the user, scheduled waiting and an optional absolute deadline. Show remaining budgets before resuming. Allow an explicit extension without resetting verified progress. Preserve the existing distinction between resuming and retrying from the beginning.

### G. Make monitoring event-driven where possible

Monitoring currently asks the model to check once and continue at the configured interval. At the default five-second interval, 500 cycles represent roughly 42 minutes of waiting alone, excluding processing time.

Store a baseline and support scheduled or event-driven wake-up, change detection and explicit notification conditions. Avoid invoking the model for unchanged data where a deterministic check is sufficient. Use existing feed and scheduling services for routine polling.

## 4. What Persistent Mode should become

Persistent Mode should be a delegated background agent that takes ownership of an outcome. The following are user-facing modes, not a proposal to replace the existing strategy implementation wholesale.

| Mode | Example | Working process |
| --- | --- | --- |
| **Produce** | Write a referenced report on European space programmes. | Understand, gather, draft, verify, improve, deliver. |
| **Process** | Classify 500 documents and produce a spreadsheet. | Discover, queue, process individually, verify, assemble. |
| **Investigate** | Establish why some feeds stopped producing articles. | Observe, hypothesise, test, compare, conclude. |
| **Monitor** | Watch ESA and NASA for significant mission announcements. | Establish baseline, sleep, detect change, notify. |
| **Optimise** | Reduce Daily News runtime without losing article quality. | Measure baseline, change, measure, compare, retain or revert. |

Optimisation is particularly useful where the agent has a measurable target and a quality threshold. Require a reversible experiment and an explicit comparison before adopting a change.

## 5. Interface redesign

### Creating a task

Lead with the desired outcome and evidence of success. Move wait seconds, maximum cycles, time limits and token budgets into advanced settings. Replace the ten-file restart demonstration as the main entry point with useful example tasks. Retain it as a diagnostic.

```text
PERSISTENT TASK
---------------------------------------------------------
What would you like me to achieve?

  Research the current state of European space launch
  capability and produce a report.

What would a successful result look like?

  A referenced HTML report comparing launch providers,
  costs and upcoming missions.

Mode          [ Automatic                     v ]
Effort        [ Standard                      v ]
Deliverable   [ HTML report                   v ]
Notify me     [ When complete or blocked      v ]

> Advanced settings

                              [ Start persistent task ]
```

Add a **Make persistent** action to ordinary KoreAgent conversations. Preview the proposed objective, constraints and acceptance checks before delegation.

### Running a task

The [current task inspector](KoreUI/KoreAgent/ui/tasks.js#L318) provides conversation access, plans, attempts and controls. Put useful outputs and meaningful activity ahead of execution bookkeeping.

```text
EUROPEAN LAUNCH CAPABILITY                       RUNNING
---------------------------------------------------------
CURRENTLY
Reading launch cost information from ESA.

DELIVERABLES
  report.html                       Draft - 2,418 words
  providers.csv                     12 records
  sources.json                      27 references

PROGRESS
  [x] Identify launch providers
  [x] Collect source material
  [>] Compare launch costs                  7 / 12
  [ ] Assess upcoming missions
  [ ] Write final report
  [ ] Verify references

RECENT ACTIVITY
  22:14:03   Retrieved ESA article
  22:14:08   Extracted Ariane 6 costs
  22:14:12   Updated comparison table

Elapsed: 18m 32s       Active processing: 14m 21s

[ Pause ] [ Add instructions ] [ View output ] [ Stop ]
```

Make partial deliverables directly accessible while work continues. Show percentages only where meaningful totals exist. When blocked, show the specific decision required, the last verified output and what will happen after the user responds. Keep detailed plans, branch comparisons and raw events in an advanced inspector.

## 6. Integration with KoreAgentNetwork

The two systems should complement each other.

| KoreAgent Persistent | KoreAgentNetwork |
| --- | --- |
| Works towards an outcome | Executes a defined process |
| Investigates unfamiliar problems | Handles repeatable operations |
| Chooses and tests approaches | Repeats successful procedures |
| Adapts to feedback | Provides predictable orchestration |

Consider the objective: *Produce a daily AI news briefing containing the ten most impactful stories, with a consistent Factory74 presentation.*

The persistent agent could discover available saved searches, test retrieval, develop a deduplication procedure, produce a sample briefing, request editorial feedback and refine the result. It could then propose the successful procedure as a reusable Agent Network for approval and scheduling.

The deliverable becomes a durable automation rather than another one-off solution. Prefer reusing approved networks where they already solve the problem. Keep publishing, sending email and enabling schedules subject to explicit permissions and duplicate prevention.

## 7. Implementation priorities

| Priority | Improvement | Benefit |
| --- | --- | --- |
| P0 | Fix completion validation and introduce scoped acceptance checks. | Prevent correct work being rejected. |
| P0 | Simplify worker checkpoints and the direct execution path. | Reduce model failures and administrative cost. |
| P0 | Persist successful individual operations. | Recover without repeating verified work. |
| P0 | Detect stalls using measured progress and classify failures. | Avoid expensive, unproductive loops. |
| P1 | Separate active budgets from pauses and waiting. | Support genuine long-term persistence. |
| P1 | Compact working context each cycle. | Reduce input cost and latency. |
| P1 | Display live operations and partial deliverables. | Make work visible and reviewable. |
| P1 | Support live instructions and clarification requests. | Allow course corrections. |
| P1 | Introduce useful built-in examples. | Demonstrate real capability. |
| P2 | Add event-driven monitoring. | Reduce idle model calls. |
| P2 | Delegate directly from chat. | Reduce setup friction. |
| P2 | Integrate with KoreAgentNetwork. | Turn successful work into reusable automation. |

### Recommended first implementation

Use a fixed snapshot of the AINews inputs and produce a local HTML digest without sending email. Save each article independently, verify its summary and source, then assemble the digest from verified items. Interrupt the run and deliberately supply a malformed checkpoint after a successful write. Demonstrate that resuming neither loses nor regenerates verified articles.

Keep the execution and verification mechanisms generic. The digest is the acceptance case, not a special-purpose path in the task engine.

## 8. Measuring success

All 37 existing [persistent-task tests](Data/datacontrol/koreunittest/tests/KoreAgent/test_persistent_tasks.py) passed during the review. They establish important mechanics, but do not demonstrate reliable completion of realistic delegated work. Add the following acceptance cases:

| Test | Expected result |
| --- | --- |
| Produce a ten-article AI digest | Valid HTML with ten distinct, grounded articles. |
| Process 100 records | Every record accounted for, no duplicates. |
| Restart halfway through processing | Continue from the last verified operation. |
| Interrupt article generation | Retry only the unfinished article. |
| Return invalid checkpoint JSON after writing a file | Preserve the successful write without repeating it. |
| Monitor an inactive feed | Remain dormant without unnecessary model calls. |
| Give an impossible requirement | Explain the blocker and request a decision. |
| Redirect a running task | Incorporate the instruction without restarting unrelated work. |
| Generate a report with exact word counts | Independently verify each section and identify individual failures. |
| Pause beyond the active processing allowance | Resume with the unused active budget unless an absolute deadline expired. |
| Interrupt delivery after submission | Reconcile the receipt or request review; never blindly resend. |

Track verified completion rate, time to first useful output, total elapsed and active time, input and output tokens, repeated operations, duplicate external actions and user interventions. Compare runs against identical inputs and criteria.

## Conclusion

Improve the execution engine first, then the interface, then integration with KoreAgentNetwork.

The practical test is whether a user can delegate substantial work at night, restart services if necessary, and return to either a verified deliverable or a specific question that genuinely requires their input. A malformed checkpoint should not become the result of the task.
