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


@workflow.defn
class AgentWorkflow:
    @workflow.run
    async def run(self, goal: str) -> str:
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
                result = await workflow.execute_activity(
                    run_tool,
                    args=[block["id"], block["name"], block["input"]],
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=RETRY,
                )
                results.append({"type": "tool_result", "tool_use_id": block["id"], **result})
            messages.append({"role": "user", "content": results})

        return f"Stopped after {MAX_STEPS} steps without finishing."
