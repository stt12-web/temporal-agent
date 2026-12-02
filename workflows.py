"""The workflow: the agent loop, written as ordinary code.

This file only decides what happens next. It never reads a file, checks the
clock, calls the network or picks a random number; activities do that. That
rule is what lets Temporal rebuild this function's state after a crash: it
runs the code again from the top and hands back the recorded result of every
activity that already finished, so `messages` ends up exactly as it was.
"""
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from activities import call_model, read_context, run_tool

MAX_STEPS = 10
RETRY = RetryPolicy(maximum_attempts=5)
# If a step's worker sends no heartbeat for this long, Temporal retries the step.
HEARTBEAT = timedelta(seconds=10)
# Tools that act outside the state file. With ask_first on, a person must say yes first.
NEEDS_APPROVAL = {"create_reminder"}


@workflow.defn
class AgentWorkflow:
    def __init__(self) -> None:
        self._waiting_on: dict[str, Any] | None = None  # the tool call a person has to decide on
        self._approved: bool | None = None  # their answer, once it arrives

    @workflow.signal
    def decide(self, approved: bool) -> None:
        """A person's yes or no, sent from outside. Ignored if the agent is not waiting for one."""
        if self._waiting_on is not None:
            self._approved = approved

    @workflow.query
    def waiting_on(self) -> dict[str, Any] | None:
        """The tool call the agent is waiting for approval on, or None."""
        return self._waiting_on

    async def _person_approves(self, block: dict[str, Any]) -> bool:
        """Stop here until a person answers. This can take a second or a week.

        Nothing runs while it waits, and the wait survives a worker restart
        the same way the rest of the run does.
        """
        self._waiting_on = {"tool": block["name"], "input": block["input"]}
        await workflow.wait_condition(lambda: self._approved is not None)
        approved = bool(self._approved)
        self._waiting_on, self._approved = None, None
        return approved

    @workflow.run
    async def run(self, goal: str, ask_first: bool = False) -> str:
        context = await workflow.execute_activity(
            read_context,
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=RETRY,
        )
        messages: list[dict[str, Any]] = [{"role": "user", "content": f"{context}\n\n{goal}"}]

        for _ in range(MAX_STEPS):
            reply = await workflow.execute_activity(
                call_model,
                messages,
                start_to_close_timeout=timedelta(seconds=90),
                heartbeat_timeout=HEARTBEAT,
                retry_policy=RETRY,
            )
            messages.append({"role": "assistant", "content": reply["content"]})

            if reply["stop_reason"] != "tool_use":
                text = "".join(b.get("text", "") for b in reply["content"] if b["type"] == "text")
                return text or f"(The model stopped with '{reply['stop_reason']}' and no text.)"

            results = []
            for block in reply["content"]:
                if block["type"] != "tool_use":
                    continue
                if ask_first and block["name"] in NEEDS_APPROVAL and not await self._person_approves(block):
                    # Not run. The model is told, the same way it is told about a tool error.
                    result = {"content": "The user declined this action. Do not try it again.", "is_error": True}
                else:
                    result = await workflow.execute_activity(
                        run_tool,
                        args=[block["id"], block["name"], block["input"]],
                        start_to_close_timeout=timedelta(seconds=30),
                        heartbeat_timeout=HEARTBEAT,
                        retry_policy=RETRY,
                    )
                results.append({"type": "tool_result", "tool_use_id": block["id"], **result})
            messages.append({"role": "user", "content": results})

        return f"Stopped after {MAX_STEPS} steps without finishing."
