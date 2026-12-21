"""The ``/swarm`` slash command body."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from zenagent.app.swarm_wiring import AppSwarmBridge
from zenagent.swarm.workspace import DirtyWorkspaceError

__all__ = ["run_swarm_command"]


async def run_swarm_command(
    argument: str,
    bridge: AppSwarmBridge,
    *,
    submit_objective: Callable[[str], Awaitable[None]] | None = None,
) -> str:
    """Dispatch ``/swarm [<objective> | status | stop | close [--force]]``."""
    raw = argument.strip()
    if not raw:
        return bridge.status_text()

    parts = raw.split()
    head = parts[0].lower()

    if head == "status" and len(parts) == 1:
        return bridge.status_text()

    if head == "stop" and len(parts) == 1:
        return await bridge.stop_all()

    if head == "resume" and len(parts) <= 2:
        target = parts[1] if len(parts) == 2 else None
        return await bridge.resume_members(name=target)

    if head == "close" and all(tok in ("--force", "-f") for tok in parts[1:]):
        force = bool(parts[1:])
        try:
            return await bridge.close(force=force)
        except DirtyWorkspaceError as exc:
            return (
                f"Cannot close swarm with uncommitted/unmerged changes: {exc}\n"
                "Commit/merge the worktree changes first, or run `/swarm close --force`."
            )

    try:
        message = await bridge.activate(raw)
    except ValueError as exc:
        return str(exc)

    if submit_objective is not None:
        await submit_objective(raw)
    return message
