"""Shared runtime hook helpers and prompt-build context."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zenagent.agent.protocol import _hook_accepts, _maybe_await

__all__ = ["PromptBuildContext", "compose_before_tool_call"]


@dataclass(frozen=True)
class PromptBuildContext:
    """Read-only context passed to ``AgentProfile.system_prompt_builder``."""

    cwd: Path
    root: Path
    tool_names: tuple[str, ...]
    mode: str
    profile_id: str
    is_subagent: bool = False


def compose_before_tool_call(*hooks: Callable[..., Any] | None) -> Callable[..., Any] | None:
    """Chain multiple ``before_tool_call`` hooks in order, short-circuiting on block."""
    active = [hook for hook in hooks if hook is not None]
    if not active:
        return None
    if len(active) == 1:
        return active[0]

    async def _chained(
        tool_call: Any,
        args: dict[str, Any],
        tool: Any = None,
        context: Any = None,
    ) -> dict[str, Any] | None:
        effective = args
        rewritten = False
        policy_meta: dict[str, Any] | None = None
        for hook in active:
            if _hook_accepts(hook, 4):
                verdict = await _maybe_await(hook(tool_call, effective, tool, context))
            elif _hook_accepts(hook, 3):
                verdict = await _maybe_await(hook(tool_call, effective, tool))
            else:
                verdict = await _maybe_await(hook(tool_call, effective))
            if isinstance(verdict, dict):
                if isinstance(verdict.get("policy"), dict):
                    policy_meta = verdict["policy"]
                if verdict.get("block"):
                    return verdict
                if isinstance(verdict.get("args"), dict):
                    effective = verdict["args"]
                    rewritten = True
        if rewritten:
            out: dict[str, Any] = {"args": effective}
            if policy_meta is not None:
                out["policy"] = policy_meta
            return out
        if policy_meta is not None:
            return {"policy": policy_meta}
        return None

    return _chained
