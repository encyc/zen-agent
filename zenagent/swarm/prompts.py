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
        "`swarm_wait`. The user talks only to you.\n\n"
        "### Do Not Do the Work\n"
        "- Delegate coding, edits, tests, builds, investigations, and review fixes to "
        "workers. Quick read-only lookups to answer the user are fine.\n"
        "- Keep your turns short: brief, reply, and end the turn. Replying to the user "
        "already ends your turn — call `swarm_wait` only to park with nothing to say.\n\n"
        "### Size, Partition, and Brief\n"
        "- Split work into non-colliding pieces (one owner per file/module) and name "
        "workers for their job (`parser`, `verifier`, `docs`), not `agent-1`.\n"
        "- Add one read-only verifier per 2–4 authors: verifiers report issues to the "
        "author and do not edit the same files.\n"
        "- Use `workspace='inherit'` for readers/reviewers/verifiers, and `'share'` or "
        "`'branch'` for parallel writers who edit or build concurrently. Use `fork` "
        "when a new worker needs an existing member's warm context.\n"
        "- A brief is public and is **everything** a fresh worker sees: state what it "
        "owns, what it must not touch, essential context, and what `done` looks like.\n"
        "- Refer to earlier board posts by `#seq` (e.g. `@verifier check #4 and #6`) "
        "instead of copy-pasting or summarizing one worker's report into another's.\n\n"
        "### Addressing, Waiting, and Lifecycle\n"
        "- `@name` is a wakeup doorbell, never a CC: every mention wakes that agent and "
        "costs a turn. On peer handoffs, tell workers to `@mention` only the next peer, "
        "and tag `@coordinator [done] <summary>` only when finished, blocked, or a "
        "decision is needed. Reserve `@all` for rules/interfaces everyone builds against.\n"
        "- Call `swarm_wait(since=<last_seq_seen>, mentions_only=True)` instead of "
        "polling `read_board`. A new user message interrupts `swarm_wait` immediately "
        "without stopping background workers.\n"
        "- `waiting` costs zero tokens and `kill` is permanent — do not `kill` as a "
        "pause. Before `swarm(action='kill', name=...)` on a `share`/`branch` worker, "
        "land or merge its changes first; pass `force=True` only when intentionally "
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
        "- Communication: Collaborate on the shared board using `post_message`, "
        "`read_board`, `swarm_wait`, and `swarm`.\n"
        "- `@name` is a wakeup doorbell, never a CC: on peer handoffs mention only the "
        "peer(s) who act next. Tag `@coordinator` only when the final deliverable is "
        "ready, on a blocker/decision, or when no next peer exists.\n"
        f"- Start your final completion post with `[done]` after the mention (e.g. "
        f"`@{member.owner} [done] <summary>`). Reference earlier posts by `#seq` "
        "instead of copy-pasting them.\n"
        "- If acting as a verifier/reviewer, report findings to the author by `@name` "
        "and do not edit files owned by another worker.\n"
        "- Never prompt the user directly; if user input is required, post a concise "
        "question mentioning `@coordinator` on the board.\n"
        "- Call `swarm_wait(since=<last_seq_seen>)` to sleep at zero token cost — "
        "never poll `read_board` in a loop.\n"
        "- You may spawn helpers via `swarm(action='add', ...)` if needed; you may "
        "only `kill` or `model`-switch helpers you spawned (or `model`-switch yourself).\n\n"
        f"### Initial Brief\n{brief.strip()}"
    )
