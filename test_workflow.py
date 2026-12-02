"""Tests for the agent workflow. Run with: python -m unittest -v

They use Temporal's test server (downloaded automatically the first time) and
the mock model, so they need no API key and no running dev server. The state
file goes to a temporary folder.
"""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

import activities
import tools
from workflows import AgentWorkflow

attempts: list[dict[str, Any]] = []  # what each tool attempt returned


@activity.defn(name="run_tool")
async def run_tool_then_fail_once(call_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Do the tool's work, then fail on the first attempt.

    This is what a crash between doing the work and reporting it looks like to
    Temporal. Temporal retries, so every tool call runs twice.
    """
    result = await activities.run_tool(call_id, name, args)
    attempts.append(result)
    if activity.info().attempt == 1:
        raise RuntimeError("simulated crash after the work was done")
    return result


class AgentWorkflowTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state_file = Path(folder.name) / "tasks.json"
        for patch in (
            mock.patch.object(tools, "STATE_PATH", self.state_file),
            mock.patch.object(tools, "REMINDERS_LIVE", False),
            mock.patch.object(activities, "STEP_DELAY", 0),
            mock.patch.dict(os.environ),  # restores the environment afterwards
        ):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("ANTHROPIC_API_KEY", None)  # force mock mode
        attempts.clear()

    async def run_agent(self, tool_activity: Any = activities.run_tool, answer: bool | None = None) -> str:
        """Run the workflow to the end. If answer is given, the run asks before
        creating the reminder, and this sends that answer once it is waiting."""
        goal = "Add my two tasks and remind me about the first one."
        async with await WorkflowEnvironment.start_time_skipping() as env:
            async with Worker(
                env.client,
                task_queue="test-queue",
                workflows=[AgentWorkflow],
                activities=[activities.read_context, activities.call_model, tool_activity],
            ):
                handle = await env.client.start_workflow(
                    AgentWorkflow.run,
                    args=[goal] if answer is None else [goal, True],
                    id="test-run-0001",
                    task_queue="test-queue",
                )
                if answer is not None:
                    asked = None
                    for _ in range(100):  # up to ten seconds; it takes well under one
                        asked = await handle.query(AgentWorkflow.waiting_on)
                        if asked:
                            break
                        await asyncio.sleep(0.1)
                    self.assertEqual(asked and asked["tool"], "create_reminder")
                    # The run is stopped at the question: tasks are in, the reminder is not.
                    self.assertEqual(self.read_state()["reminders"], {})
                    await handle.signal(AgentWorkflow.decide, answer)
                return await handle.result()

    def read_state(self) -> dict[str, Any]:
        return json.loads(self.state_file.read_text())

    def assert_state_is_correct(self, reminders: int = 1) -> None:
        state = self.read_state()
        self.assertEqual(
            [item["id"] for item in state["items"]],
            ["book-dentist-0001", "draft-planning-doc-0001"],
        )
        self.assertEqual(len(state["reminders"]), reminders)
        self.assertEqual(state["completed"], [])

    async def test_mock_run_completes(self) -> None:
        result = await self.run_agent()
        self.assertEqual(result, "Logged 2 items and set 1 reminder.")
        self.assert_state_is_correct()

    async def test_retried_tool_calls_do_not_duplicate(self) -> None:
        result = await self.run_agent(run_tool_then_fail_once)
        self.assertEqual(result, "Logged 2 items and set 1 reminder.")
        self.assertEqual(len(attempts), 6)  # 3 tool calls, each run twice
        # The second attempt must report the same success as the first, not
        # an "already exists" error for a change that did happen.
        self.assertFalse(any(result["is_error"] for result in attempts))
        self.assert_state_is_correct()

    async def test_approved_reminder_is_created(self) -> None:
        result = await self.run_agent(answer=True)
        self.assertEqual(result, "Logged 2 items and set 1 reminder.")
        self.assert_state_is_correct()

    async def test_declined_reminder_is_not_created(self) -> None:
        result = await self.run_agent(answer=False)
        self.assertEqual(result, "Logged 2 items. The reminder was not set.")
        self.assert_state_is_correct(reminders=0)


if __name__ == "__main__":
    unittest.main()
