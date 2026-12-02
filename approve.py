"""See what a run is waiting for approval on, or answer it.

    python approve.py <workflow-id>        show what the agent wants to do
    python approve.py <workflow-id> yes    let it go ahead
    python approve.py <workflow-id> no     tell it not to
"""
import asyncio
import sys

from temporalio.client import Client

from workflows import AgentWorkflow


async def main() -> None:
    args = sys.argv[1:]
    if not args or len(args) > 2 or (len(args) == 2 and args[1] not in ("yes", "no")):
        print(__doc__)
        return
    client = await Client.connect("localhost:7233")
    handle = client.get_workflow_handle(args[0])

    if len(args) == 1:
        # A query is answered by a worker running the workflow code, so a
        # worker has to be up for this to return.
        waiting_on = await handle.query(AgentWorkflow.waiting_on)
        if waiting_on:
            print("Waiting for approval on:", waiting_on)
        else:
            print("Nothing is waiting for approval.")
    else:
        # A signal is stored by the Temporal server, so this works even when
        # no worker is running. The workflow sees it when a worker is back.
        await handle.signal(AgentWorkflow.decide, args[1] == "yes")
        print(f"Sent '{args[1]}' to {handle.id}.")


if __name__ == "__main__":
    asyncio.run(main())
