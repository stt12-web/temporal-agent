"""Start one agent run and wait for the result.

    python start.py                    run with the default request
    python start.py "your request"     run with your own
    python start.py --ask              wait for a person's yes before creating a reminder
"""
import asyncio
import sys
import time

from temporalio.client import Client

from worker import TASK_QUEUE
from workflows import AgentWorkflow


async def main() -> None:
    ask_first = "--ask" in sys.argv[1:]
    goal = " ".join(arg for arg in sys.argv[1:] if arg != "--ask") or (
        "I need to book a dentist appointment and draft the Q1 planning doc. "
        "Remind me about the dentist on December 4 at 9am."
    )
    client = await Client.connect("localhost:7233")
    handle = await client.start_workflow(
        AgentWorkflow.run,
        args=[goal, ask_first],
        id=f"agent-{int(time.time())}",
        task_queue=TASK_QUEUE,
    )
    print(f"Started workflow {handle.id}")
    print(f"Watch it at http://localhost:8233/namespaces/default/workflows/{handle.id}")
    if ask_first:
        print(f"It will stop before creating a reminder. See what it asks: python approve.py {handle.id}")
    print("Result:", await handle.result())


if __name__ == "__main__":
    asyncio.run(main())
