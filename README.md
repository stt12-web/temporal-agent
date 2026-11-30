# Durable agent on Temporal

A small demo of an AI agent loop running as a Temporal workflow. I built it to learn Temporal by moving a real agent of mine onto it.

The agent is a plain loop: ask the model what to do, run the tools it asks for, give the results back, repeat. Run that as a normal script and a crash halfway through loses the conversation, and can leave a job half done. Here each model call and each tool call is a Temporal activity, so progress is saved after every step. Kill the worker in the middle of a run, start it again, and the agent carries on from the step it was on.

The agent is a task manager. You tell it what is on your mind, and it records tasks in a JSON file and can set reminders. The two tools come from a task agent I already had, which ran as an ordinary Python script on the Anthropic API.

## What is in here

| File | What it does |
|---|---|
| `workflows.py` | The agent loop, written as a Temporal workflow. It only decides what happens next |
| `activities.py` | The steps that touch the outside world: read the starting state, call the model, run a tool |
| `tools.py` | The tools as plain Python, with no Temporal code: `write_state` and `create_reminder` |
| `worker.py` | The process that runs the workflow and activity code |
| `start.py` | Starts one agent run and prints the result |
| `test_workflow.py` | Two tests that run the workflow on Temporal's test server |

## Run it

You need Python 3.10 or newer and the Temporal CLI (`brew install temporal`).

```bash
python3 -m venv env
source env/bin/activate
pip install -r requirements.txt
```

Terminal 1, the Temporal dev server:

```bash
temporal server start-dev
```

Terminal 2, the worker:

```bash
source env/bin/activate
python worker.py
```

Terminal 3, start a run:

```bash
source env/bin/activate
python start.py
```

`start.py` prints a link to the run in the Temporal web UI at http://localhost:8233. Open it to watch each step land in the workflow's event history. The tasks end up in `tasks.json`.

## The demo: crash it

1. Delete `tasks.json` if it exists, so you start clean.
2. Run `python start.py`.
3. While it is working, press Ctrl+C in the worker terminal.
4. The run does not fail. In the web UI the workflow is still Running, with one pending activity and no worker to run it.
5. Start the worker again with `python worker.py`.
6. The agent continues and `start.py` prints the result.

What to look for afterwards:

- In the event history, the steps that finished before the crash appear once. They were not run again. The step that was interrupted shows a second attempt.
- `tasks.json` has two tasks and one reminder, the same as a run with no crash.

Each step pauses for five seconds so there is time to do this. Set `STEP_DELAY=0` to turn that off.

There are two ways to stop the worker, and they behave differently:

| How the worker stops | What Temporal knows | When the interrupted step is retried |
|---|---|---|
| Ctrl+C | The worker shuts down cleanly and reports the unfinished activity as failed | As soon as a worker is back |
| `kill -9` (a real crash) | Nothing. A dead worker looks the same as a slow one | After the activity's timeout runs out: up to 30 seconds for a tool, 90 for a model call |

## Mock mode and real mode

With no API key the model is a short script, so the demo runs offline and costs nothing. To call Claude, set the key as an environment variable in the worker's terminal before starting the worker:

```bash
export ANTHROPIC_API_KEY=your-key
python worker.py
```

Then give it something to do:

```bash
python start.py "I need to renew my passport and send the budget draft by Friday. Remind me about the passport tomorrow at 9am."
```

The worker prints which mode it is in when it starts. If your shell already exports the key and you want mock mode, start the worker with `env -u ANTHROPIC_API_KEY python worker.py`.

The key is only read from the environment. It is never written to a file by this code. The model defaults to `claude-sonnet-5-5`.

## The tools

- `write_state` applies one change to the task list in `tasks.json`: add, update, complete or drop.
- `create_reminder` sets a reminder. By default this is a dry run that records the reminder in `tasks.json`, so the demo runs on any machine. On a Mac, set `REMINDERS_LIVE=1` to create real Apple Reminders.

Settings, all optional environment variables read by the worker:

| Variable | Default | What it does |
|---|---|---|
| `ANTHROPIC_API_KEY` | not set | When set, the worker calls Claude instead of the mock script |
| `AGENT_MODEL` | `claude-sonnet-5-5` | Which Claude model to call |
| `STEP_DELAY` | `5` | Seconds each step pauses, to leave time to kill the worker |
| `STATE_PATH` | `tasks.json` in this folder | Where the task list is kept |
| `REMINDERS_LIVE` | not set | Set to `1` to create real Apple Reminders (macOS only) |
| `REMINDERS_LIST` | `Reminders` | Which Reminders list to add to |

## Tests

```bash
python -m unittest -v
```

The tests need no API key and no running dev server. They use the test environment from `temporalio.testing`, which downloads a small test server the first time.

- `test_mock_run_completes` runs the whole workflow in mock mode and checks the result and the state file.
- `test_retried_tool_calls_do_not_duplicate` makes every tool call fail once after it has done its work, so Temporal runs each one twice. It checks the state file is the same as a clean run and that the second attempt reports the same success as the first.

## What this shows

- **Durable execution.** The conversation lives in a local variable in the workflow (`messages`). Temporal records the result of every activity. When a new worker picks up a run, it runs the workflow function again from the top and hands back the recorded results instead of running those activities again. That is how `messages` is rebuilt after a crash.
- **Retries.** A failed model call or tool call is retried by Temporal, up to five attempts. The policy is declared in `workflows.py`. There is no retry loop in the agent code, and the Anthropic client's own retries are turned off so there is one retry policy, not two. Errors that will not fix themselves, such as a bad API key, are marked as not retryable.
- **Idempotency.** An activity can run more than once, for example when a worker dies after doing the work but before reporting it. Each tool call has an id from the model, and that id stays the same across retries. `write_state` saves the id in the same file write as the change, and skips the change if the id is already there. Reminders are keyed by the same id. For Apple Reminders, which has no such key, the id is written into the reminder's notes and checked before creating.
- **Separation of orchestration and work.** The workflow decides what happens next and does nothing else. Reading the clock, reading and writing files, and calling the model all happen in activities. The workflow has to give the same decisions every time it is re-run, so anything that could differ between runs is kept out of it.
- **Two kinds of failure.** If a tool says no (an unknown task id, a date it cannot read), that is an answer, and it goes back to the model as a failed tool result so the model can correct itself. If the tool could not run at all, the activity fails and Temporal retries it.

## What it does not do

This is a learning project, not a production design. Things I know are missing or simplified:

- **No heartbeats.** After a real crash, Temporal waits for the activity timeout before it retries. Heartbeats would let it notice sooner. I have not added them.
- **History grows with the conversation.** The full message list is passed into every model call, and Temporal records it each time. That is fine for a short run. A long conversation would need a different approach.
- **One run at a time.** The tools read the JSON file, change it and write it back. Two runs writing at the same moment could overwrite each other.
- **The Apple Reminders check is not atomic.** It looks for an existing reminder and then creates one, as two steps.
- **The list of applied call ids is never trimmed.**
- **The dev server keeps everything in memory.** Stopping `temporal server start-dev` loses all runs. The crash demo stops the worker, not the server.
- **No human in the loop.** There are no signals or queries, so you cannot talk to a run while it is in progress.
