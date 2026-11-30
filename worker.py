"""The worker: the process that actually runs your workflow and activity code.

This is the one you kill in the demo. Start it again and the agent resumes.
"""
import asyncio
import logging
import os

from temporalio.client import Client
from temporalio.worker import Worker

from activities import MODEL, call_model, read_context, run_tool
from workflows import AgentWorkflow

TASK_QUEUE = "agent-tasks"


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    client = await Client.connect("localhost:7233")
    worker = Worker(
        client,
        task_queue=TASK_QUEUE,
        workflows=[AgentWorkflow],
        activities=[read_context, call_model, run_tool],
    )
    mode = f"Claude ({MODEL})" if os.environ.get("ANTHROPIC_API_KEY") else "mock (no ANTHROPIC_API_KEY set)"
    print(f"Worker running. Model: {mode}.")
    print("Press Ctrl+C to stop (that is the crash in the demo).")
    await worker.run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nWorker stopped.")
