# KoreCron

KoreCron schedules KoreUnitTest, KoreTest2 and saved KoreAgentNetwork workflows.
It dispatches each trigger on a worker thread, so a long test run does not
delay other schedules. Manual runs do not advance the next scheduled run.

## Results

- Test jobs start a session with `POST /api/sessions`, then poll the runner's
  `/status` for the same build every five seconds for up to 75 minutes.
  Success requires a nonempty build with every test passed. Counts include
  earlier results for that build, not just cases run in this session.
  Failed or pending cases, a change of build, or a monitoring error prevent
  success. KoreTest2 can leave cases pending after its one-hour budget;
  the next session resumes outstanding work.
- Network jobs require every returned block to complete.

Use `GET /api/triggers` to check `run_status` and `last_outcome`. Test
outcomes include the build and pass, fail and pending counts when available.
See the corresponding runner dashboard for individual failures.

## API and storage

| Endpoint | Purpose |
|---|---|
| `GET /api/targets` | Available targets |
| `GET/POST /api/triggers` | List or create triggers |
| `PUT/DELETE /api/triggers/{trigger_id}` | Update or remove a trigger |
| `POST /api/triggers/{trigger_id}/run` | Queue a manual run |
| `/status`, `/ui` | Service status and browser UI |

The `datacontrol/korecron` directory under the data root holds `triggers.json`,
`scheduler_state.json` and `scheduler_run_history.json` (last 50 attempts per trigger).
