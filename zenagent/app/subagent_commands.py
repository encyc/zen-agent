"""The ``/subagents`` command body: list, steer, or kill running subagents."""

from __future__ import annotations

from zenagent.subagent.registry import UnknownSubagentError, get_subagent_manager

__all__ = ["run_subagents_command"]

_USAGE = "Usage: /subagents [steer <id> <message> | kill <id>]"


async def run_subagents_command(argument: str) -> str:
    """List running subagents, ``steer <id> <message>``, or ``kill <id>``."""
    raw = argument.strip()
    manager = get_subagent_manager()

    if not raw:
        rows = [
            f"{run.subagent_id}  {run.status}  {run.name}"
            for run in manager.list()
            if run.status == "running"
        ]
        if not rows:
            return "no running subagents"
        return "\n".join(rows)

    parts = raw.split(None, 2)
    action = parts[0].lower()
    if action == "steer":
        if len(parts) < 3 or not parts[2].strip():
            return _USAGE
        target, message = parts[1], parts[2].strip()
        try:
            run = manager.steer(target, message)
        except (UnknownSubagentError, ValueError) as exc:
            return str(exc)
        return f"steered {run.subagent_id}"

    if action == "kill":
        if len(parts) != 2:
            return _USAGE
        target = parts[1]
        try:
            run = await manager.kill(target)
        except UnknownSubagentError as exc:
            return str(exc)
        return f"killed {run.subagent_id}"

    return _USAGE
