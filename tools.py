"""The agent's tools, as plain Python. There is no Temporal code in this file.

These come from my existing task agent: write_state keeps a list of tasks in a
JSON file, and create_reminder makes an Apple Reminder.

One thing changed to make them safe under Temporal. Temporal may run an
activity more than once (for example when a worker crashes after doing the
work but before reporting back). So every tool takes the tool call id and uses
it to make sure that running the same call twice has the same effect as
running it once. That property is called idempotency.
"""
import datetime
import json
import os
import subprocess
from pathlib import Path
from typing import Any

STATE_PATH = Path(os.environ.get("STATE_PATH") or Path(__file__).parent / "tasks.json")

# Off by default so the demo runs on any machine and never touches your real
# Reminders by accident. Set REMINDERS_LIVE=1 on a Mac to create real ones.
REMINDERS_LIVE = os.environ.get("REMINDERS_LIVE") == "1"
REMINDERS_LIST = os.environ.get("REMINDERS_LIST", "Reminders")

EMPTY_STATE: dict[str, Any] = {
    "items": [],          # open tasks
    "completed": [],      # tasks that were completed or dropped
    "reminders": {},      # reminders recorded in dry-run mode, keyed by tool call id
    "applied_calls": {},  # tool call id -> result, for every write already applied
}


class ToolError(Exception):
    """The tool ran and the answer is no (bad input, unknown item, and so on).

    Running it again would give the same answer, so this goes back to the model
    as a failed tool result instead of being retried by Temporal.
    """


def read_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return json.loads(json.dumps(EMPTY_STATE))
    return {**json.loads(json.dumps(EMPTY_STATE)), **json.loads(STATE_PATH.read_text())}


def _save(state: dict[str, Any]) -> None:
    """Write to a temp file, then swap it in. The file is never half written."""
    tmp = STATE_PATH.with_name(STATE_PATH.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False))
    os.replace(tmp, STATE_PATH)


def state_summary(state: dict[str, Any]) -> str:
    """A compact view of the state for the model: one short entry per task."""
    skip = {"next_action", "context", "created"}

    def compact(item: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in item.items() if k not in skip and v not in (None, False, "")}

    return json.dumps(
        {
            "items": [compact(i) for i in state["items"]],
            "completed": [compact(i) for i in state["completed"][-20:]],
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )


def write_state(call_id: str, operation: str, item_id: str, fields: dict[str, Any] | None = None) -> str:
    """Apply one change to the task list: add, update, complete or drop.

    Idempotency: the call id is saved in applied_calls in the same file write
    as the change itself. Either both are on disk or neither is. If this call
    id is already there, the change was made by an earlier attempt, so return
    the saved result and change nothing.
    """
    state = read_state()
    if call_id in state["applied_calls"]:
        return state["applied_calls"][call_id]

    fields = fields or {}
    today = datetime.date.today().isoformat()
    items = state["items"]
    existing = next((i for i in items if i["id"] == item_id), None)

    if operation == "add":
        if existing:
            raise ToolError(f"item_id {item_id!r} already exists; use update instead")
        items.append(
            {
                "id": item_id,
                "title": item_id,
                "next_action": "",
                "context": "",
                "lane": "personal",
                "status": "open",
                **fields,
                "created": today,
                "last_touched": today,
            }
        )
    elif operation in ("update", "complete", "drop"):
        if not existing:
            raise ToolError(f"no open item with id {item_id!r}")
        existing["last_touched"] = today
        if operation == "update":
            existing.update(fields)
        else:
            existing["status"] = "done" if operation == "complete" else "dropped"
            items.remove(existing)
            state["completed"].append(existing)
    else:
        raise ToolError(f"unknown operation {operation!r}")

    result = f"ok: {operation} {item_id}"
    state["applied_calls"][call_id] = result
    _save(state)
    return result


def create_reminder(call_id: str, title: str, due_iso: str, notes: str = "") -> str:
    """Create a reminder with a due date.

    Dry-run mode (the default) records the reminder in the state file under
    its call id, so a repeat of the same call overwrites the same entry.

    Live mode creates a real Apple Reminder. Reminders has no idempotency key,
    so the call id is stamped into the reminder's notes and the script only
    creates the reminder if no reminder with that stamp exists yet.
    """
    try:
        due = datetime.datetime.fromisoformat(due_iso)
    except ValueError as e:
        raise ToolError(f"could not read due_iso {due_iso!r}: {e}") from e

    if not REMINDERS_LIVE:
        state = read_state()
        state["reminders"][call_id] = {"title": title, "due": due_iso, "notes": notes}
        _save(state)
        return f"reminder recorded (dry run): {title} @ {due_iso}"

    def quote(text: str) -> str:
        return text.replace("\\", "\\\\").replace('"', '\\"')

    stamp = f"[agent call {call_id}]"
    body = f"{notes}\n{stamp}".strip()
    when = due.strftime("%B %-d, %Y %-I:%M:%S %p")
    script = f'''
        tell application "Reminders"
          tell list "{quote(REMINDERS_LIST)}"
            if (count of (reminders whose body contains "{quote(stamp)}")) is 0 then
              make new reminder with properties {{name:"{quote(title)}", body:"{quote(body)}", due date:date "{when}"}}
              return "created"
            end if
            return "already existed"
          end tell
        end tell'''
    # A timeout or a missing osascript raises here, and Temporal retries it.
    done = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=15)
    if done.returncode != 0:
        raise ToolError(f"Reminders refused: {done.stderr.strip()}")
    return f"reminder {done.stdout.strip()}: {title} @ {due_iso}"


def run(call_id: str, name: str, args: dict[str, Any]) -> str:
    """Run one tool by name."""
    try:
        if name == "write_state":
            return write_state(call_id, args["operation"], args["item_id"], args.get("fields"))
        if name == "create_reminder":
            return create_reminder(call_id, args["title"], args["due_iso"], args.get("notes", ""))
    except KeyError as e:
        raise ToolError(f"missing argument {e}") from e
    raise ToolError(f"unknown tool {name!r}")
