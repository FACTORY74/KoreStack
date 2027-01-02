# KoreAgentLab

KoreAgentLab checks the first tool call against a predefined expectation.
Open **Supporting Services → KoreAgentLab** after starting KoreStack.
The default address is [localhost port 29623](http://127.0.0.1:29623/).
For development, run `python KoreAgentLab/main.py` with KoreAgent2, KoreLLM
and KoreFeed available. Use a single server process per database.

## Run a batch

**Tool execution** is the default. Run all available tests or select one tool to
preview its exact prompt and run it individually. [execution.py](execution.py)
uses the shared [file contracts](../KoreFile/tools.py) for prompts and expected outcomes. The selector receives the prompt
without the expected tool name. The model must propose a real native call.

Only the advertised target may run. Duplicate calls, invalid arguments,
unexpected paths and unrelated operations are blocked. The worker runs
Agent2's local skill executor in a fresh process with temporary data roots,
an empty service registry and disposable test files. No chat or news records
are used. The checks cover local time, system information, reading, writing,
appending, directory creation, existence, file and folder searches, listing and working directory changes.
Inspect the result and arguments in each expanded row. A request, execution
and verified outcome are separate counts. Extra skills or calls can trigger
review even when the result was verified. A missing target in the catalogue
is an infrastructure error.

The two **News** modes retain generated prompt tests. Choose 1?50 cases and
an optional seed. These modes stop at selection or a native call proposal.
They never execute generated requests.

The service stays idle until triggered. POST JSON to `/api/batches` using
one of the following bodies.

- `{"suite":"execution"}` runs all fixed tests.
- `{"suite":"execution","target":"file_read"}` runs one test.
- `{"suite":"news","count":5,"seed":42,"probe":true}` checks proposed calls.
  Set `probe` to false for selection only. Existing requests containing only
  count, seed or probe retain their original news behaviour.

GET `/api/tests` lists expected tools and their prompts.
HTTP 202 returns the batch ID and seed. An overlapping request returns 409.
GET `/api/report` returns the latest batch, the last 100 batch summaries
and tool totals. Use `?batch=123` for a specific batch. POST to
`/api/batches/123/stop` to stop after the current case.

## How news tests work

1. Load Agent2's local schemas, registered skills and web policy. Reuse its
   catalogue, threshold and initial tool instructions. Freeze this catalogue
   in the batch. The synthetic request has no history or Working Data.
2. Shuffle up to 250 recent KoreFeed receipts, removing repeated IDs,
   normalized headlines and equivalent URL paths. Rotate through shuffled
   skills and choose one target function per story. A seed reproduces the
   sampling for identical inputs. The news and generated text can change.
3. Generate a request from the headline, source, skill scope and schema.
   Screen it in a fresh model context before selection. Invalid candidates
   are logged and skipped. There is no retry or recursive correction.
4. Send only the generated request and ordinary empty turn state to the
   decision model with the normal catalogue questions. Save every probability,
   selected skill and offered tool. Optionally ask chat for native calls.
   Retain the proposed names, then stop. Never call an execution endpoint.

A **target hit** means the intended tool was offered in selection mode or
requested in proposal mode. **Exact** also requires no extra skills or calls.
The denominator includes passes and review cases. Skips and infrastructure
errors are excluded. Tool totals combine screened cases in the same mode,
including different deployed models. Inspect a case for its models, tokens,
latency, source, assessment, proposals and decision scores.

Treat review items as leads. A different tool may be equally effective, and
the generator and screener use the same configured chat model. No argument
correctness, execution, subsequent reasoning or answer quality is inferred.
Check the prompt and scope before changing the catalogue.

## Operational limits

The database is `datacontrol/koreagentlab/lab.sqlite3` under the suite data
root. Results persist after each stage. Restart marks unfinished batches
interrupted and keeps completed cases. No automatic resume, retention purge,
training or changes to agent settings occur. Limit access as for KoreLLM logs.

Execution uses at most two and news uses at most four priority-4 KoreLLM requests per case with 60-second
queue and 120-second inference limits. HTTP failures stop the batch.
No recurring job is installed. Set a budget and retention policy before
scheduling regular work. See the [longer-term specification](../KoreAgentLab-specification.md).
