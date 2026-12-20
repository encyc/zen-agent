"""Compact protocol system prompts for Coding Swarm coordinator and workers."""

from __future__ import annotations

from typing import Protocol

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

    return (
        "## Coding Swarm Coordinator Protocol\n"
        f"{title_line}"
        f"{roster_block}"
        "You are the coordinator of an active Coding Swarm collaborating on a shared "
        "message board using four tools: `swarm`, `post_message`, `read_board`, and "
        "`swarm_wait`.\n"
        "- Spawn workers with `swarm(action='add', name=..., brief=..., workspace=...)`.\n"
        "  Use `workspace='inherit'` for readers/reviewers/verifiers, and `'share'` or "
        "`'branch'` for parallel writers who edit or build concurrently.\n"
        "- Briefs are posted publicly on the board with `@<name>`. Use `post_message` "
        "with `@name` or `@all` to coordinate.\n"
        "- Use `swarm_wait(since=head_seq, mentions_only=True)` to sleep at zero token "
        "cost while waiting for workers to report back. A new message from the user "
        "interrupts `swarm_wait` immediately without stopping background workers.\n"
        "- Before `swarm(action='kill', name=...)` on a `share`/`branch` worker, land "
        "or merge its changes first; only pass `force=True` when intentionally "
        "discarding uncommitted or unmerged work.\n"
        "- Keep the main chat concise: synthesize worker findings and ask the user "
        "directly when clarification is needed."
    )


def build_worker_prompt(member: MemberRecord, brief: str) -> str:
    """Return the worker protocol prompt including identity, workspace, and brief."""
    workspace_detail: str = member.workspace
    if member.worktree_path:
        workspace_detail = f"{member.workspace} ({member.worktree_path})"
    if member.branch:
        workspace_detail = f"{workspace_detail}, branch={member.branch}"

    return (
        f"## Coding Swarm Worker: {member.name}\n"
        f"- Identity: `{member.name}` (owner: `{member.owner}`, depth: {member.depth})\n"
        f"- Workspace: {workspace_detail}\n"
        "- Communication: You collaborate on a shared message board using "
        "`post_message`, `read_board`, `swarm_wait`, and `swarm`.\n"
        f"- Report progress, handoffs, and completion via `post_message` mentioning "
        f"`@{member.owner}` (or peers by `@name`).\n"
        "- Never prompt the user directly; if user input is required, post a concise "
        "question mentioning `@coordinator` on the board.\n"
        "- When waiting for replies or next steps, call `swarm_wait(since=<last_seq>)` "
        "to park at zero token cost.\n"
        "- You may spawn helpers via `swarm(action='add', ...)` if needed; you may "
        "only `kill` or `model`-switch helpers you spawned (or `model`-switch yourself).\n\n"
        f"### Initial Brief\n{brief.strip()}"
    )
