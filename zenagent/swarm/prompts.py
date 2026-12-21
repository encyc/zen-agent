"""Protocol system prompts for Coding Swarm coordinator and workers.

Templates live in ``zenagent/prompts/blocks/swarm_coordinator.md`` and
``zenagent/prompts/blocks/swarm_worker.md`` and are registered in
:mod:`zenagent.prompts.spec`.
"""

from __future__ import annotations

from typing import Protocol

from zenagent.prompts.registry import read_block
from zenagent.prompts.render import render
from zenagent.swarm.types import MemberRecord, SwarmSnapshot

__all__ = [
    "build_coordinator_prompt",
    "build_worker_prompt",
]


class _SnapshotSource(Protocol):
    def snapshot(self) -> SwarmSnapshot: ...


def build_coordinator_prompt(session: _SnapshotSource | SwarmSnapshot) -> str:
    """Return the coordinator protocol block injected while a Swarm is active."""
    snap = session if isinstance(session, SwarmSnapshot) else session.snapshot()
    title_line = f"Swarm title: {snap.title}\n" if snap.title else ""
    alive = [m for m in snap.members if m.state != "killed"]
    if alive:
        roster_lines = "\n".join(
            f"- {m.name} ({m.state}, model={m.model}, workspace={m.workspace})"
            for m in alive
        )
        roster_block = f"Current roster:\n{roster_lines}\n"
    else:
        roster_block = "Current roster: (no workers spawned yet)\n"

    return render(
        read_block("swarm_coordinator"),
        {"title_line": title_line, "roster_block": roster_block},
    ).strip()


def build_worker_prompt(member: MemberRecord, brief: str) -> str:
    """Return the worker protocol prompt including identity, workspace, and brief."""
    workspace_detail: str = member.workspace
    if member.worktree_path:
        workspace_detail = f"{member.workspace} ({member.worktree_path})"
    if member.branch:
        workspace_detail = f"{workspace_detail}, branch={member.branch}"

    return render(
        read_block("swarm_worker"),
        {
            "member_name": member.name,
            "owner": member.owner,
            "depth": str(member.depth),
            "workspace_detail": workspace_detail,
            "brief": brief.strip(),
        },
    ).strip()
