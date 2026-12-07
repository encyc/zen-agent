"""Agent identity for runtime assembly.

An ``AgentProfile`` is the role-side half of runtime assembly: who the agent
is (id, kind, label) and which capabilities it gets (tool policy, persona
fragment, plugins/skills/MCP/templates, session ownership). ``RuntimeOptions``
keeps the generic run knobs; the profile carries the assembly policy that used
to leak into ``Runtime`` as a pile of flags.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = ["AgentProfile", "PromptBuildContext"]


@dataclass(frozen=True)
class PromptBuildContext:
    """Read-only context passed to ``AgentProfile.system_prompt_builder``."""

    cwd: Path
    root: Path
    tool_names: tuple[str, ...]
    mode: str
    profile_id: str
    is_subagent: bool = False


@dataclass(frozen=True)
class AgentProfile:
    """Who an agent is and what its runtime may assemble.

    ``id`` is stable within a project (``main``, a task child, or a named
    subagent role); ``kind`` is the ledger vocabulary. The ``work_item``/
    ``task`` correlation stays in the run scope because it changes per run, not
    per profile.
    """

    id: str = "main"
    kind: str = "coding"
    label: str = ""
    description: str = ""
    tools_allow: tuple[str, ...] | None = None
    extra_tools: tuple[Any, ...] = ()
    extra_prompt: str = ""
    system_prompt_builder: Callable[[PromptBuildContext], str] | None = None
    skill_filter: Callable[[Any], bool] | None = None
    model_override: str | None = None
    thinking_override: str | None = None
    before_tool_call: Callable[..., Any] | None = None
    plugins: bool = True
    skills: bool = True
    templates: bool = True
    mcp: bool = True
    context_files: bool = True

    def run_scope(self, **extra: Any) -> dict[str, Any]:
        """The scope a run recorder stamps on this agent's runs."""
        scope: dict[str, Any] = {"kind": self.kind, "agentId": self.id}
        if self.label:
            scope["label"] = self.label
        scope.update(extra)
        return scope
