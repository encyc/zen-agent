"""Protocol system prompts for Coding Swarm coordinator and workers.

Templates live in ``zenagent/prompts/blocks/swarm_coordinator.md`` and
``zenagent/prompts/blocks/swarm_worker.md`` and are registered in
:mod:`zenagent.prompts.spec`.
"""

from __future__ import annotations

from typing import Protocol

from zenagent.prompts.registry import read_block
from zenagent.prompts.render import render
from zenagent.providers.router import VALID_TIERS, RouterConfig
from zenagent.swarm.types import MemberRecord, SwarmSnapshot

_LEGACY_MODEL_CHOICE = (
    "- **Model choice**: Always omit `model` on `add` so every worker runs on "
    "your own model. Never pick a different model on your own initiative — "
    "only pass `model` when the user explicitly requests one, or when "
    "switching away from a failed/quota-exhausted model."
)


_TIER_GUIDANCE: dict[str, str] = {
    "fast": (
        "`fast`: read-only searches, log parsing, doc/comment edits, simple "
        "boilerplate, straightforward verification."
    ),
    "balanced": (
        "`balanced`: standard feature implementation, unit tests, moderate "
        "bug fixes, code review."
    ),
    "strong": (
        "`strong`: complex architecture, cross-module refactors, tricky "
        "concurrency or root-cause debugging."
    ),
}


def _model_choice_guidance(router_config: RouterConfig | None) -> str:
    if router_config is None or not router_config.enabled:
        return _LEGACY_MODEL_CHOICE
    configured = router_config.configured_tiers()
    tier_lines = [
        f"  - {_TIER_GUIDANCE[tier]}"
        for tier in VALID_TIERS
        if tier in configured
    ]
    if tier_lines:
        header = (
            "- **Model choice**: Provider Router is enabled. On `add`, pass "
            "`tier` (from what Settings configures: "
            + ", ".join(f"`{tier}`" for tier in VALID_TIERS if tier in configured)
            + ") instead of picking a model:"
        )
        body = "\n".join(tier_lines)
    else:
        header = (
            "- **Model choice**: Provider Router is enabled but no tier is "
            "configured yet; omit `model` so workers inherit your model."
        )
        body = ""
    tail = (
        "\n- Omit `model` unless the user explicitly requested a specific "
        "`provider/model-id`. If a worker hits a harder-than-expected problem, "
        "escalate with `swarm(action='model', name=..., tier='strong')` when "
        "the `strong` tier is configured."
    )
    return "\n".join(part for part in (header, body) if part) + tail


def _helper_tier_note(router_config: RouterConfig | None) -> str:
    if router_config is None or not router_config.enabled:
        return ""
    return (
        " When spawning helpers you may pass a difficulty `tier` "
        "(`fast`/`balanced`/`strong`) instead of `model`."
    )

__all__ = [
    "build_coordinator_prompt",
    "build_worker_prompt",
]


class _SnapshotSource(Protocol):
    def snapshot(self) -> SwarmSnapshot: ...


def build_coordinator_prompt(
    session: _SnapshotSource | SwarmSnapshot,
    *,
    router_config: RouterConfig | None = None,
) -> str:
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
        {
            "title_line": title_line,
            "roster_block": roster_block,
            "model_choice_guidance": _model_choice_guidance(router_config),
        },
    ).strip()


def build_worker_prompt(
    member: MemberRecord,
    brief: str,
    *,
    router_config: RouterConfig | None = None,
) -> str:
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
            "helper_tier_note": _helper_tier_note(router_config),
        },
    ).strip()
