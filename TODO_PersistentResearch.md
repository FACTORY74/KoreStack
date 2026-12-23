# Persistent mode for long-running local work

Implementation update, 23 December 2026. The opt-in [long-running workspace](KoreAgent/README.md#long-running-workspace) implements local source snapshots, adaptive passage selection, recursive questions, bounded synthesis, review, selective repair, checkpoints and [spare capacity admission](KoreLLM/README.md#spare-capacity). Ordinary persistent tasks keep their existing worker. The remainder describes the wider design and proposed pilot.

The [structured investigation strategy](KoreAgent/README.md#structured-workspace-investigations) adds a fixed acceptance contract, separate per-topic evidence requests, local retrieval, scoped challenges, targeted revision and a paired workspace benchmark. Standard workspaces remain available.

Still open for discussion and measurement

- Workspaces currently reason over a brief and local text. Adding general tools, executable experiments and external actions requires a scoped permission and receipt model for isolated workers.
- The controller adapts short batches and limits context by input size. Model-specific context calibration, semantic question matching and a comparison against the earlier controller at equal cost remain open.
- Source refresh is explicit. Structural changes require a new run. Continuous monitoring, safe draft reclamation and multi-document publishing are future work.
- Measure foreground latency under sustained load and compare the admission heuristic against simple idle scheduling before raising throughput. The multi-day pilot below has not run.

## Design goal

Give a small local model the ability to finish work it could never fit in one context. A user should be able to set an outcome, constraints and budget, leave KoreStack running for days and return to useful, inspectable work. Planning, execution, revision and recovery must all work with the same local model. No external planner, manual task breakdown or larger fallback model is assumed.

**The unit of work is one result another step can use.** It could be a classified record, a failing test, a comparison, a proposed subplan or a revised chapter. A model turn may produce one such result. A file operation, a model response and an accepted result are three different events.

At every restart the store must answer five questions without calling the model. What are we trying to achieve? What is already usable? What can proceed now? What is preventing the rest? Which version of the deliverable can I open?

## Where the existing design runs out

| Current mechanism | Keep | Extend |
| --- | --- | --- |
| [TaskStore](KoreAgent/app/persistent_tasks.py) | User controls, task identity, run history, deadlines and budgets | Track independently resumable items inside a run. A failed branch should leave unrelated work runnable. |
| [Worker](KoreAgent/app/task_execution.py) | Short turns, batch recovery and completion review | Replace reliance on the last summary, five operations and eight output paths with retrieval for the selected item. Allow new items after the initial batch. |
| [Operations](KoreAgent/app/task_operations.py) | Durable intents, file checks and receipts | Associate operations with an attempt. Avoid loading all operations and rechecking every output to run one small step. |
| Working Data | Familiar names and tools for manipulating a small working set | Keep large collections outside the session snapshot. Save changed records individually. |
| [KoreLLM](KoreLLM/app/scheduler.py) | Local inference, queue, model selection and accounting | Offer spare capacity one bounded call at a time. |

## 1. Working storage

Give each run a workspace. Its durable index lives alongside the current SQLite task tables. Large files live under a run-specific directory. The model sees short names and typed tools. KoreStack owns paths, stable IDs, versions, hashes and transactions.

| Area | Contents | Read and retention rules |
| --- | --- | --- |
| Brief | Objective, constraints, output description, acceptance checks, permissions, budget and dated instructions | Include the relevant requirements on every assignment. Preserve earlier versions when redirected. |
| Inbox | Source references, captured bytes or immutable versions, retrieval times and hashes | Index once. Read a range or page on demand. A changed source creates a new version. |
| Work list | Items, parents, dependencies, priorities, estimates, state, wake conditions and attempts | Query ready items and blockers directly. Never paste the entire backlog into a prompt. |
| Scratch | Per-item Working Data, draft files and partial tool results | Persist through interruptions. Keep drafts private to the item until explicitly promoted. Reclaim only unreferenced drafts after retention expires. |
| Shared results | Accepted records, tables, documents, tests, decisions and links to the inputs that justify them | Address by ID and version. Index selected text with SQLite FTS. Keep earlier versions for replay and comparison. |
| Published checkpoints | Manifest of accepted result versions, assembled output, known gaps and checks | Keep the last usable local edition available during revision. External delivery is a separate operation subject to existing permissions. |
| Journal | Attempt IDs, tool intents and receipts, model call IDs, token counts, elapsed time and failure reasons | Append events. Build the progress view from indexed state. Keep the journal out of routine prompts. |

### Minimum storage contract

Reuse the existing task and run IDs. Add the following logical records, initially in the same database so item acceptance and new work can commit together.

- `items` holds item ID, parent, brief version, purpose, expected output, check, state, priority, estimate, due time, lease generation and expiry.
- `dependencies` links a consumer item to a prerequisite and records which accepted version it used. Parent grouping and execution order are independent.
- `artifacts` holds a logical name, version, schema, producing attempt, status, hash and either a small value or a file reference. `artifact_inputs` records provenance down to source passages or table rows when available.
- `attempts` records the selected input versions, model and prompt version, limits, actual usage, outcome and failure signature. Link existing operations and KoreLLM calls to the attempt.
- `editions` pins a consistent set of artifact versions and its verification report. A draft cannot replace the current edition.

Index by run and item state, dependency target and artifact identity. Store large files under immutable names, write through a temporary file, verify the hash and rename before committing a reference. A crash can leave an unreferenced file. Reconcile by attempt and hash before regenerating it. Never assume a filesystem rename and SQLite commit are one atomic operation.

The worker needs a small vocabulary. List a collection with a cursor, search within scope, open a named range, save a draft, submit a result, propose children or report a blocker. Bind the current item and allowed operations in software. A model need not emit a database, invent filenames or reproduce the task state as JSON.

## 2. How a small model organises a large task

### Start with a useful sample

1. Save the original request unchanged. Extract the deliverable and explicit constraints. Record assumptions separately so a guessed requirement cannot silently become a completion gate.
2. Inspect available tools and input metadata in code. Give the model a small representative sample and ask what a useful intermediate result would look like. Reuse known formats when they fit.
3. Produce one real result and exercise its check. If that fails, adjust the method while the cost is small. Preserve the sample as an example for later workers.
4. Expand only the next layer of work. Code can enumerate files and records. The model can identify conceptual divisions, missing information or competing approaches. Both create the same kind of work item.

### Split, solve and combine

Each assignment states a single question or operation, its input references, expected output and a check. Split when the inputs exceed the available context, when the item combines independently testable outcomes, or when repeated attempts fail for the same reason.

| Shape of work | How to divide it | How to put it back together |
| --- | --- | --- |
| Many similar records | Partition stable IDs into measured batches | Join on ID and check omissions and duplicates in code |
| A difficult question | Ask for a few distinct subquestions and what each would establish | Compare answers, preserve disagreements and identify the next discriminating test |
| A long document | Define sections and shared terms, then draft sections independently | Assemble deterministically and schedule checks for cross-section consistency |
| An optimisation | Capture a baseline, propose one reversible change per trial | Run identical tests, compare results and retain only verified improvements |
| Monitoring | Save a baseline and wake on a change | Recompute affected results and produce a delta |

Start with a few children per planning call. Require each to explain how its output helps its parent. Reject dependency cycles, exact duplicates and proposals outside scope. Compare similar proposals against existing items before accepting more. Bound open work per branch and reserve budget for combining and checking results. A branch can grow again after it delivers something useful.

For thousands of items, combine small groups into checked intermediate tables or summaries, then combine those results. Preserve references to originals at every level. Calculate counts and totals from records directly. Schedule a separate cross-group comparison so relationships cut by the original partition can still be discovered.

### Construct the next prompt

Measure the usable context for the selected model and reserve space for the answer, tool responses and system instructions first. An illustrative 8,000-token call might use 1,000 for instructions and constraints, 500 for the assignment, 3,500 for selected inputs, 1,000 for examples or prior findings and 2,000 for tools and output. Measure actual token use and adjust.

Load required dependency outputs first, then retrieve relevant examples, exceptions and contrary evidence. If required material will not fit, divide the work or permit paged reads. Keep IDs and offsets so the worker can return to the original. Never silently truncate a required input.

A worker might receive this entire assignment alongside two short source excerpts.

> Decide whether reports A and B describe the same event. Compare actor, action, location and date. Return same, different or uncertain, with one passage reference from each report. If uncertain, state the missing fact.

KoreStack validates the choice and references, stores the comparison and schedules further investigation if needed. The model does not need to remember the other 20,000 comparisons, calculate a budget or decide which process should run next.

### Adapt to the model

Record acceptance rate, latency, input size and failure reason by model and operation. Begin with one record. Grow a batch only after repeated success. Shrink it after truncation or omissions. If extraction succeeds but reconciliation fails, keep the extractions and split only the comparison. If a response is malformed, recover verified effects first and request only the missing field. Repeating the same failed check against unchanged bytes earns no progress.

Use deterministic checks for identities, counts, references, schemas and executable tests. For judgement, ask the same local model in a fresh context to find a specific error using the original evidence. Agreement alone cannot establish a fact. Keep unresolved disagreements visible and permit an unknown result when the task allows it.

## 3. Scheduling at three levels

| Owner | Decision | Inputs |
| --- | --- | --- |
| KoreCron and task controls | When may this job run? | Calendar, deadline, pause, observations, budget and user instructions |
| KoreAgent | Which useful item should run next? | Dependencies, priority, age, estimated cost, available tools and remaining budget |
| KoreLLM | Can this particular model call start now? | Live demand, resident model, expected duration, reserved jobs and foreground latency target |

### A scheduling pass

1. Reconcile expired leases and outstanding tool intents. Wake only items whose dependencies, timers or observations changed. Check cancellation, deadline and budget before dispatch.
2. Select a runnable job by user priority and fair rotation among peers. Charge service by actual active time so a job with long calls cannot monopolise the machine. Within a job, prefer work that unblocks the deliverable. Age neglected branches and periodically assemble the best available edition.
3. Run bounded local indexing, joins and checks in a separate limited queue when they require no model. Avoid concurrent writes to shared mutable tools. Keep legacy stateful Agent sessions serial until their contexts can be isolated.
4. For inference, reserve an estimated allowance and lease one ready item in a short transaction. Ask KoreLLM for immediate admission. On deferral release both, schedule a wake on capacity or a delayed retry, and consume no cycle or failure allowance. Never hold a database transaction or the shared Agent turn queue while waiting for capacity.
5. On admission run one bounded call. Record actual usage including rejected answers. If another call is needed, checkpoint the intermediate result and compete for capacity again. Check remaining budget before each call, including review and synthesis.
6. Validate the result against its pinned inputs and current lease generation. In one transaction accept the artifact, settle the attempt, release dependencies and enqueue any approved follow-up work. A late response from an expired lease cannot overwrite newer work.

The scheduler should reserve enough time and tokens to assemble and check a partial result. When that reserve is reached, stop expanding and finish the best available edition. Report what remains. A depleted budget is distinct from success.

### State and recovery

| Situation | Next action |
| --- | --- |
| Prerequisite missing | Wait on the dependency. Run independent siblings. |
| No suitable inference slot | Defer without occupying the worker. Try a shorter ready item if one fits. |
| Invalid result | Retry the smallest failed part with a concrete reason. On repeated failure split, change method or park it. |
| Worker dies after writing | Reconcile the intent and verified bytes. Resume at validation if possible. |
| External effect has no receipt | Reconcile with the destination or block that operation for review. Never blindly repeat it. |
| Source or instruction changes | Find consumers of the superseded version. Recheck affected descendants, preserve unrelated work and keep the previous edition accessible. |
| Nothing ready | Explain whether the job is complete, waiting for an event, genuinely blocked or budget-limited. Sleep without polling the model. |

A finite job completes when its required outputs pass their checks and every required item is accepted or explicitly accounted for under the brief. An open-ended investigation can instead reach a stable edition and sleep until new evidence arrives. Stop speculative expansion when successive review periods yield no improvement. Ask the user only for decisions that change scope, require authority or cannot be resolved from available evidence.

## 4. Worked example across several days

Suppose the user asks KoreStack to organise 10,000 saved news reports into an event archive and explain how the important stories developed. The numbers below illustrate the intended behaviour.

| Time | Controller action | Local model assignment | Durable result |
| --- | --- | --- | --- |
| Day 1, first minute | Index files, hash bytes, assign IDs, identify unreadable files | None | Inventory and exceptions |
| Day 1, first quiet gap | Select a diverse sample and validate one extraction | Extract actor, event, date and supporting passage from one report | Tested record format and example |
| Day 1, later | Generate batches, reduce batch size when dates are missed | Extract only assigned records | Individually accepted rows, even when a sibling fails |
| Overnight | Group likely matches using metadata and text search | Decide ambiguous pairs and explain uncertainty | Versioned event membership and disputed pairs |
| Day 2, restart | Recover a staged file, expire abandoned leases, resume pending checks | None for already verified rows | Same accepted results with no duplicate work |
| Day 2, interactive traffic | Defer background calls, run local coverage checks | None until capacity returns | Missing IDs and conflicting dates queued for repair |
| Day 2, quiet gap | Select an event with conflicting dates | Distinguish announcement, approval and delivery | Corrected timeline with references |
| Day 3 | Assemble timelines and compare across groups | Identify important changes and challenge unsupported conclusions | Searchable archive, dated briefing and unresolved questions |
| Later correction | Follow dependencies from one changed source | Reassess just its affected events | Updated edition and explanation of changes |

The same controller can organise a software investigation. Replace documents with test cases, extraction with reproduction, event grouping with failure classification and the briefing with a patch and test report. Keep scheduling, storage, recovery and budgets unchanged.

## 5. How to build this without imposing a workflow on every task

Keep the core contract small. Each item has a purpose, versioned inputs, an output, a check and a state. A simple task can have one item. Branching, research schemas, monitoring, batch sizing and review frequency are optional policies. Do not require a planning ceremony or a bespoke plugin for each new user objective.

1. **First vertical slice.** Add opt-in item and artifact records to TaskStore. Wrap an existing batch with per-item checkpoints, scoped Working Data, a deterministic join and an inspectable manifest. Start with one worker. Preserve existing tasks and their resume semantics.
2. **Local autonomy.** Let the worker propose a split, a new dependency or a repair. Validate proposals in code. Add retrieval, version invalidation and bounded combination. Demonstrate a task whose full input exceeds context and whose useful subdivisions were unknown at startup.
3. **Spare capacity.** Add immediate admission and per-call accounting to KoreLLM. Instrument deferrals, online time and foreground delays. Compare against an idle-only rule before adding forecasts.
4. **Operator view.** Show current edition, ready work, active item, blocked dependencies, why each item was selected, costs and next wake condition. Support pause, redirect, inspect and retry of one branch. Normal progress must require no supervision.

### Acceptance test for capability amplification

Use the same small local model, fixed inputs and identical total allowance for the current worker and the proposed controller. Give each the same user-level objective without a prewritten decomposition. Include a record-processing task and an open-ended investigation. Disable external inference and score against held-out checks after each run.

- Compare accepted coverage, factual errors, useful output per inference hour, time to first usable edition, repeated input and human interventions. Count planning, failed calls and review in the cost.
- Interrupt between file write and commit, inject malformed replies, change one source, withdraw model capacity and restart the services. Verify no lost accepted work, no duplicate effects and no unnecessary regeneration.
- Test with 100, 1,000 and 10,000 records. Measure prompt size, database work per item and recovery time. A larger backlog should not enlarge the prompt for the same assignment.
- Demonstrate that an interactive request arriving during background work is served within an agreed latency target. Measure the worst case as well as the median. A scheduler cannot preempt an already running generation today.
- Scale into millions of tokens only when the controller completes more of the brief correctly at comparable cost or solves an objective the existing worker cannot complete. A busy machine alone is insufficient evidence.

## 6. Local measurements and scheduling details

At review time the local hub held 259 calls from 23:07 on 22 December through 13:39 on 23 December, none at P4. About 128 minutes had active inference. The longest gap between recorded calls was 439 minutes. There is no availability record proving the host was running throughout. The single configured slot runs calls to completion. [Scheduling](KoreLLM/app/scheduler.py) promotes P4 to effective P1 after six minutes. [Task dispatch](KoreAgent/app/persistent_tasks.py) can hold the serial Agent queue during a turn, including inference waits.

1. Introduce an opt-in opportunistic class for background work. Keep regular P4 fairness. Run isolated, read-only research calls outside the serial interactive turn queue. Never bypass KoreLLM. Admit only when unpaused, no higher demand is waiting, a slot is free and the expected duration fits before the next reserved KoreCron run. Recheck atomically at admission. Return deferred immediately on contention, release the lease and charge no retry or active work time.
2. Begin with a configurable quiet period and short calls. Calibrate input and output limits against measured tail latency, including model loading. Avoid model changes for speculative work. A timeout does not guarantee the provider freed the GPU. Keep the slot occupied until confirmed finished. Test a foreground arrival mid-generation and measure added wait.
3. Record online heartbeats and 15-minute aggregates by weekday, model and priority for several weeks. Keep the existing seven-day raw log retention. Separate online idle, offline, paused, foreground work and research. Exclude research from foreground demand estimates. Forecast the probability of an uninterrupted interval only with repeated observations. Use live queue state and known schedules as overrides.
4. Replay demand in simulation first. Track foreground p95 and worst added wait, scheduled job lateness, usable idle seconds captured, deferrals and accepted findings per hour. Start live only after agreeing a latency target. Disable opportunistic admission if the target is breached.

### Cost of repeated work

The saved eight-cycle investigation used 123,477 tokens, including 118,125 input tokens. It made 24 file reads across nine distinct fingerprints. Its report contained both requested URLs. The current verifier already handles this case and passed on replay. This illustrates why a cheap deterministic check and a saved artifact can be more valuable than another model turn.

Across 32 successful P3 calls the hub reported 87,168 output tokens in 3,033 inference seconds. At that workload's aggregate rate, ten million **output** tokens would take about 97 active hours. Ten million **total** tokens is a different budget. Measure the pilot's prompt mix, elapsed time, retries and useful findings before estimating days to completion.

## Appendix. Optional research policy and pilot

### What is actually holding up AI infrastructure?

Track announced computing capacity through funding, permission, power connection, equipment delivery, construction and operation. For each project, identify the strongest evidence of its current stage, the constraint most likely to delay it, a competing explanation and the next observable event that would change that assessment.

Start with an example question. When a council approves three data centres, how much capacity can we count as operational? Approval establishes a planning milestone. Look for separate evidence of a grid connection and commissioning. Record missing evidence as unknown. Follow the same question across jurisdictions, then test whether the apparent differences reflect reporting practices.

Produce a local, browsable project register, a dated evidence timeline per project, a comparison across regions and a weekly brief of changed conclusions. Each material statement links to a passage, including contrary evidence. Surface the best unresolved questions and show which earlier conclusions changed and why. Never add together planned and operational capacity, or mix electrical power with compute performance.

### A test we can run now

Local manifests are in datauser/PersistentTasks/AI-infrastructure-pilot-20261223. They contain references and body hashes, not frozen copies. Resolve by domain and entry ID, check the URL and SHA-256 of UTF-8 page_text, then snapshot matched text before processing. Record unavailable or changed rows. Do not silently substitute newer text.

The selection covers SpaceAndTechNews, BusinessNews, EuropeGovNews, NorthAmericaGovNews, Global_News and UKResearchFunding. It takes non-deleted entries over 800 characters with a headline mentioning AI, artificial intelligence, data centres, Nvidia, GPUs, semiconductors, chips, OpenAI or Anthropic. Keep the earliest ingestion per exact URL. This is a broad candidate set with irrelevant stories and possible syndication. Ingestion dates measure when KoreStack saw an item.

1. Give the worker read-only access to the 276 initial records ingested before 22 December. Screen 30 first. Hand-check a sample of inclusions and exclusions. Freeze the same input for a simple one-pass summary baseline.
2. Select up to five well-evidenced projects. Record the state, evidence and disconfirming observations for each. Save a versioned brief even if there are fewer than five. If the sample lacks follow-ups, identify missing primary sources before scaling.
3. Interrupt a write and restart. Confirm exactly one accepted result per work item, no lost references and no reprocessing of completed items. Compare output quality and inference seconds with the baseline.
4. Lock the first assessment before releasing the 53 later records from later.json. Match new reporting to existing claims and revise only affected conclusions. Log genuine changes, repeated reporting and unresolved disputes separately. No relevant updates is a valid result. This is a replay of evidence updates, not a blind forecast of events unknown to the model.
5. Audit 20 material claims or all if fewer. Require every citation to resolve and manually check that each passage supports the precise claim. Compare missed developments, unsupported claims, duplicate events and corrections against the baseline. Expand only if the extra work improves those measures. Budget the pilot at up to 500,000 reported tokens with a checkpoint at 100,000. Treat 10 million as a possible later ceiling.

Let the model propose avenues. Let software merge duplicates, enforce scope and allocate work. For this pilot, initially spend 60% of inference time on high-impact open questions, 20% on contradiction checks, 10% on neglected areas and 10% on synthesis. Rebalance from measured yield. Park a branch after three attempts without new evidence. Reopen on new evidence or instruction.
