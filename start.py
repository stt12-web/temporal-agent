"""Start one agent run and wait for the result."""
import asyncio
import sys
import time

from temporalio.client import Client

from worker import TASK_QUEUE
from workflows import AgentWorkflow


async def main() -> None:
    goal = " ".join(sys.argv[1:]) or (
        "I need to book a dentist appointment and draft the Q1 planning doc. "
        "Remind me about the dentist on December 4 at 9am."
    )
    client = await Client.connect("localhost:7233")
    handle = await client.start_workflow(
        AgentWorkflow.run,
        goal,
        id=f"agent-{int(time.time())}",
        task_queue=TASK_QUEUE,
    )
    print(f"Started workflow {handle.id}")
    print(f"Watch it at http://localhost:8233/namespaces/default/workflows/{handle.id}")
    print("Result:", await handle.result())


if __name__ == "__main__":
    asyncio.run(main())
