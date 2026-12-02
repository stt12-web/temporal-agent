"""Activities: the steps that touch the outside world and can fail.

Everything that reads a clock, a file, the network or a random number lives
here, never in the workflow. Temporal records the result of each activity. If
the worker crashes, finished activities are not run again; the workflow picks
up at the next one.

With no ANTHROPIC_API_KEY this runs in MOCK mode: the "model" is a short
script, so the demo works offline and costs nothing. Set the key to call
Claude for real.
"""
import asyncio
import contextlib
import datetime
import os
from typing import Any

from temporalio import activity
from temporalio.exceptions import ApplicationError

import tools

# Each step pauses on purpose so there is time to kill the worker mid-run.
STEP_DELAY = float(os.environ.get("STEP_DELAY", "5"))
MODEL = os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")

SYSTEM_PROMPT = """\
You are a task management agent for one user. You turn what the user tells you \
into concrete next actions and keep them in a state file.

- The first user message starts with today's date and a <current_state> block. \
That is the state at the start of this run. Read it directly; there is no tool \
for reading state.
- Call write_state once per change.
- For an add, give title, next_action (a literal next physical action, not a \
category), context, and lane (work, personal or side-project). Set due_date \
only when the user gave a deadline.
- If the user mentions something that is already in the state, update that \
item instead of adding a duplicate.
- Call create_reminder only when the user explicitly asks to be reminded.
- If a tool returns an error, fix the call or tell the user. Do not repeat the \
same call unchanged.
- Reply in one to three short sentences that say what you did."""

TOOLS = [
    {
        "name": "write_state",
        "description": "Apply a single change to the task list. Call once per change.",
        "input_schema": {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string",
                    "enum": ["add", "update", "complete", "drop"],
                    "description": "add: new item. update: change fields on an open item. "
                    "complete: mark done. drop: mark dropped.",
                },
                "item_id": {"type": "string", "description": "Short kebab-case id for the item."},
                "fields": {
                    "type": "object",
                    "description": "For add: title, next_action, context, lane, and optionally "
                    "due_date (YYYY-MM-DD). For update: only the fields to change. "
                    "Omit for complete and drop.",
                },
            },
            "required": ["operation", "item_id"],
        },
    },
    {
        "name": "create_reminder",
        "description": "Create a reminder with a due date. Only when the user asks to be reminded.",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "due_iso": {
                    "type": "string",
                    "description": "Local date and time in ISO 8601, e.g. 2026-05-06T09:00:00",
                },
                "notes": {"type": "string"},
            },
            "required": ["title", "due_iso"],
        },
    },
]


@contextlib.asynccontextmanager
async def heartbeating():
    """While a step runs, tell Temporal every two seconds that this worker is alive.

    If the heartbeats stop, Temporal knows the worker is gone once the
    heartbeat timeout set in workflows.py has passed, and retries the step.
    Without heartbeats it would have to wait for the step's full timeout.
    """

    async def beat() -> None:
        while True:
            activity.heartbeat()
            await asyncio.sleep(2)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()


@activity.defn
async def read_context() -> str:
    """Read the clock and the state file once, at the start of a run.

    A workflow may not look at the clock or the disk itself, so it asks this
    activity and works from the recorded answer.
    """
    state = await asyncio.to_thread(tools.read_state)
    today = datetime.date.today()
    return (
        f"Today's date is {today:%Y-%m-%d} ({today:%A}).\n"
        f"<current_state>\n{tools.state_summary(state)}\n</current_state>"
    )


def _mock_model(messages: list[dict[str, Any]], run_id: str) -> dict[str, Any]:
    """A scripted stand-in for the model: add two tasks, set a reminder, answer.

    Ids include the workflow id so each run gets its own, the way real tool
    call ids are unique.
    """
    tag = run_id[-4:]
    script = [
        [
            {
                "id": f"{run_id}-call-1",
                "name": "write_state",
                "input": {
                    "operation": "add",
                    "item_id": f"book-dentist-{tag}",
                    "fields": {
                        "title": "Book dentist appointment",
                        "next_action": "Call the dentist and ask for a morning slot",
                        "lane": "personal",
                    },
                },
            },
            {
                "id": f"{run_id}-call-2",
                "name": "write_state",
                "input": {
                    "operation": "add",
                    "item_id": f"draft-planning-doc-{tag}",
                    "fields": {
                        "title": "Draft Q1 planning doc",
                        "next_action": "Open a blank doc and write the three headings",
                        "lane": "work",
                    },
                },
            },
        ],
        [
            {
                "id": f"{run_id}-call-3",
                "name": "create_reminder",
                "input": {"title": "Book dentist appointment", "due_iso": "2026-12-04T09:00:00"},
            },
        ],
    ]
    tool_turns = sum(1 for m in messages if m["role"] == "user" and isinstance(m["content"], list))
    if tool_turns < len(script):
        return {
            "stop_reason": "tool_use",
            "content": [{"type": "tool_use", **call} for call in script[tool_turns]],
        }
    reminder_failed = any(result["is_error"] for result in messages[-1]["content"])
    text = "Logged 2 items. The reminder was not set." if reminder_failed else "Logged 2 items and set 1 reminder."
    return {"stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}


@activity.defn
async def call_model(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """One model call: send the conversation, get back text or tool requests."""
    activity.logger.info("Calling model (%d messages so far)", len(messages))
    async with heartbeating():
        await asyncio.sleep(STEP_DELAY)
        if not os.environ.get("ANTHROPIC_API_KEY"):
            return _mock_model(messages, activity.info().workflow_id)
        return await _call_claude(messages)


async def _call_claude(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """The real model call. Only used when ANTHROPIC_API_KEY is set."""
    import anthropic  # imported here so mock mode works without the package

    # max_retries=0: Temporal does the retrying, so there is one retry policy, not two.
    client = anthropic.AsyncAnthropic(max_retries=0)
    try:
        resp = await client.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
            cache_control={"type": "ephemeral"},  # prompt caching for the repeated prefix
            output_config={"effort": "low"},
        )
    except (
        anthropic.AuthenticationError,
        anthropic.PermissionDeniedError,
        anthropic.BadRequestError,
        anthropic.NotFoundError,
    ) as e:
        # A bad key, bad request or unknown model will not fix itself. Tell
        # Temporal not to retry. Everything else (rate limits, 5xx, network)
        # raises normally and is retried.
        raise ApplicationError(f"{type(e).__name__}: {e.message}", non_retryable=True) from e

    usage = resp.usage
    activity.logger.info(
        "Model replied: stop_reason=%s, input tokens=%s, read from cache=%s, output tokens=%s",
        resp.stop_reason,
        usage.input_tokens,
        usage.cache_read_input_tokens,
        usage.output_tokens,
    )
    return {
        "stop_reason": resp.stop_reason,
        "content": [block.model_dump(exclude_none=True) for block in resp.content],
    }


@activity.defn
async def run_tool(call_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run one tool and return a tool result for the model.

    call_id is the id the model gave this tool call. It stays the same when
    Temporal retries this activity, which is what lets the tools detect a
    repeat and avoid doing the work twice.
    """
    activity.logger.info("Running tool %s (call id %s)", name, call_id)
    async with heartbeating():
        try:
            # Tools do blocking file and subprocess work, so run them on a thread.
            output = await asyncio.to_thread(tools.run, call_id, name, args)
            result = {"content": output, "is_error": False}
        except tools.ToolError as e:
            result = {"content": f"error: {e}", "is_error": True}
        # The pause comes after the work on purpose. Killing the worker here is
        # the hard case: the change is on disk but Temporal was never told.
        await asyncio.sleep(STEP_DELAY)
    return result
