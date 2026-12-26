"""Child tool policy, worktree write-containment, and child spec assembly."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zenagent.agent.hooks import PromptBuildContext, compose_before_tool_call
from zenagent.agent.protocol import AgentTool
from zenagent.prompts.registry import read_block
from zenagent.prompts.render import render
from zenagent.providers.catalog import Model
from zenagent.providers.router import RouteDecision
from zenagent.skills import build_skill_tool, skills_prompt_index

__all__ = [
    "ChildSpec",
    "assemble_child_spec",
    "child_allowed",
    "child_tool_names",
    "wrap_worktree_gate",
]

_CHILD_TOOL_DENYLIST = frozenset(
    {"subagent", "subagent_control", "ask", "todo", "rewind"}
)
_CHILD_TOOL_DENY_PREFIXES = ("memory", "checkpoint")
_WRITE_TOOLS = frozenset({"write_file", "edit_file"})


@dataclass(frozen=True)
class ChildSpec:
    """Resolved model, tools, system prompt, and gate for one child dispatch."""

    model: Model
    api_key: str
    thinking: str | None
    child_tools: list[AgentTool]
    system_prompt: str
    before_tool_call: Callable[..., Any] | None
    profile_id: str = ""
    requested_tier: str = ""
    route_fallback: str = ""


def child_allowed(tool: AgentTool, *, auto: bool) -> bool:
    """Whether a child may see ``tool`` under the parent's permission mode."""
    if tool.name in _CHILD_TOOL_DENYLIST:
        return False
    if tool.name.startswith(_CHILD_TOOL_DENY_PREFIXES):
        return False
    return auto or tool.approval == "read"


def child_tool_names(base_tools: Sequence[AgentTool], *, auto: bool = False) -> set[str]:
    """Names of the tools a child may see from ``base_tools`` under ``auto``."""
    return {tool.name for tool in base_tools if child_allowed(tool, auto=auto)}


def wrap_worktree_gate(
    parent_gate: Callable[..., Any] | None, worktree_root: Path
) -> Callable[..., Any]:
    """Contain child file writes inside ``worktree_root`` before consulting parent gate."""
    root = worktree_root.resolve()

    async def _gate(
        tool_call: Any, args: dict[str, Any], tool: AgentTool | None = None
    ) -> Any:
        effective_args = args
        if isinstance(args, dict) and isinstance(args.get("path"), str):
            raw = args["path"].strip()
            if raw:
                candidate = Path(raw).expanduser()
                resolved = (
                    candidate.resolve()
                    if candidate.is_absolute()
                    else (root / candidate).resolve()
                )
                tool_name = getattr(tool_call, "name", "") or (
                    tool.name if tool is not None else ""
                )
                if tool_name in _WRITE_TOOLS and not resolved.is_relative_to(root):
                    return {
                        "block": True,
                        "reason": (
                            f"isolated worktree child cannot write outside "
                            f"{root}: {resolved}"
                        ),
                    }
                effective_args = {**args, "path": str(resolved)}
        if parent_gate is None:
            return None
        res = parent_gate(tool_call, effective_args, tool)
        return await res if inspect.isawaitable(res) else res

    return _gate


def _default_child_system_prompt(child_tools: Sequence[AgentTool]) -> str:
    return render(
        read_block("subagent_child_system"),
        {"child_tools": ", ".join(tool.name for tool in child_tools) or "(none)"},
    )


def _resolve_model_settings(
    *,
    model: Model,
    api_key: str,
    thinking: str | None,
    model_override: str,
    tier: str = "",
    sub_profile: Any,
    resolve_model: Callable[[str], tuple[Model, str]] | None,
    route_model: Callable[..., RouteDecision] | None = None,
) -> tuple[Model, str, str | None, str, str]:
    """Resolve ``(model, key, thinking, requested_tier, route_fallback)``.

    Precedence: explicit ``model_override`` > ``tier`` (via ProviderRouter) >
    profile ``model_override`` > inherit parent. ``route_model`` is a live
    callback reading the runtime's current router config and catalog.
    """
    live_model = model
    live_key = api_key
    live_thinking = thinking
    profile_model = (
        str(sub_profile.model_override).strip()
        if sub_profile is not None and sub_profile.model_override
        else ""
    )
    if route_model is None:
        effective_ref = model_override.strip() or profile_model
        if effective_ref:
            if resolve_model is None:
                raise ValueError("the model parameter is not available in this build")
            live_model, live_key = resolve_model(effective_ref)
            live_thinking = "medium" if live_model.reasoning else "off"
        if (
            sub_profile is not None
            and sub_profile.thinking_override is not None
            and not model_override.strip()
        ):
            live_thinking = sub_profile.thinking_override
        return live_model, live_key, live_thinking, "", ""

    fallback_model = model
    fallback_key = api_key
    fallback_thinking = thinking
    if profile_model:
        if resolve_model is None:
            raise ValueError("the model parameter is not available in this build")
        fallback_model, fallback_key = resolve_model(profile_model)
        if sub_profile is not None and sub_profile.thinking_override is not None:
            fallback_thinking = sub_profile.thinking_override
        else:
            fallback_thinking = "medium" if fallback_model.reasoning else "off"
    decision = route_model(
        explicit_model=model_override,
        tier=tier,
        fallback_model=fallback_model,
        fallback_api_key=fallback_key,
    )
    live_model, live_key = decision.model, decision.api_key
    if decision.source in ("explicit", "tier"):
        live_thinking = "medium" if decision.model.reasoning else "off"
    else:
        live_thinking = fallback_thinking
    return (
        live_model,
        live_key,
        live_thinking,
        decision.requested_tier or "",
        decision.fallback_reason or "",
    )


def _profile_skills(
    sub_profile: Any,
    session_skills: Callable[[], Sequence[Any]] | None,
) -> list[Any]:
    allow_skill_tool = bool(
        sub_profile.skills
        and (
            sub_profile.tools_allow is None
            or "read_skill" in sub_profile.tools_allow
        )
    )
    if not allow_skill_tool or session_skills is None:
        return []
    all_skills = list(session_skills())
    if sub_profile.skill_filter is not None:
        return [s for s in all_skills if sub_profile.skill_filter(s)]
    return all_skills


def _assemble_profiled_tools(
    base_tools: Sequence[AgentTool],
    sub_profile: Any,
    *,
    auto: bool,
    sub_skills: list[Any],
    max_skill_body_bytes: int | None,
) -> list[AgentTool]:
    if sub_profile.tools_allow is not None:
        candidates = [t for t in base_tools if t.name in sub_profile.tools_allow]
    else:
        candidates = list(base_tools)
    by_name = {tool.name: tool for tool in candidates}
    for extra in sub_profile.extra_tools:
        by_name[extra.name] = extra
    if sub_skills:
        by_name["read_skill"] = (
            build_skill_tool(sub_skills, max_body_bytes=max_skill_body_bytes)
            if max_skill_body_bytes is not None
            else build_skill_tool(sub_skills)
        )
    else:
        by_name.pop("read_skill", None)
    return [tool for tool in by_name.values() if child_allowed(tool, auto=auto)]


def _assemble_profiled_prompt(
    sub_profile: Any,
    child_tools: Sequence[AgentTool],
    sub_skills: list[Any],
    *,
    cwd: Path,
    root: Path,
    mode: str,
) -> str:
    if sub_profile.system_prompt_builder is not None:
        prompt = sub_profile.system_prompt_builder(
            PromptBuildContext(
                cwd=cwd,
                root=root,
                tool_names=tuple(t.name for t in child_tools),
                mode=mode or "ask",
                profile_id=sub_profile.id,
                is_subagent=True,
            )
        )
    else:
        prompt = _default_child_system_prompt(child_tools)
    if sub_skills:
        skill_block = skills_prompt_index(sub_skills)
        if skill_block:
            prompt = f"{prompt}\n\n{skill_block}"
    if sub_profile.extra_prompt and sub_profile.extra_prompt.strip():
        prompt = f"{prompt}\n\n{sub_profile.extra_prompt.strip()}"
    return _append_ssh_hosts_prompt(prompt, child_tools)


def _append_ssh_hosts_prompt(prompt: str, child_tools: Sequence[AgentTool]) -> str:
    if not any(tool.name in ("ssh_exec", "ssh_transfer") for tool in child_tools):
        return prompt
    from zenagent.prompts import render
    from zenagent.prompts.registry import read_block
    from zenagent.ssh.store import enabled_ssh_hosts
    from zenagent.tools.ssh import format_ssh_hosts_entries

    entries = format_ssh_hosts_entries(enabled_ssh_hosts())
    if not entries:
        return prompt
    block = render(read_block("ssh_hosts"), {"entries": entries})
    return f"{prompt}\n\n{block}"


def assemble_child_spec(
    *,
    model: Model,
    api_key: str = "",
    thinking: str | None = None,
    base_tools: Sequence[AgentTool] = (),
    auto: bool = False,
    mode: str = "",
    cwd: Path | None = None,
    root: Path | None = None,
    model_override: str = "",
    tier: str = "",
    resolve_model: Callable[[str], tuple[Model, str]] | None = None,
    route_model: Callable[..., RouteDecision] | None = None,
    sub_profile: Any = None,
    before_tool_call: Callable[..., Any] | None = None,
    main_before_tool_call: Callable[..., Any] | None = None,
    session_skills: Callable[[], Sequence[Any]] | None = None,
    max_skill_body_bytes: int | None = None,
    worktree_root: Path | None = None,
) -> ChildSpec:
    """Resolve model, tools, system prompt, and tool gate for a child dispatch."""
    live_model, live_key, live_thinking, requested_tier, route_fallback = (
        _resolve_model_settings(
            model=model,
            api_key=api_key,
            thinking=thinking,
            model_override=model_override,
            tier=tier,
            sub_profile=sub_profile,
            resolve_model=resolve_model,
            route_model=route_model,
        )
    )
    child_gate = (
        wrap_worktree_gate(before_tool_call, worktree_root)
        if worktree_root is not None
        else before_tool_call
    )
    eff_cwd = worktree_root if worktree_root is not None else (cwd or Path.cwd())
    eff_root = root if root is not None else eff_cwd

    if sub_profile is not None:
        child_gate = compose_before_tool_call(child_gate, sub_profile.before_tool_call)
        sub_skills = _profile_skills(sub_profile, session_skills)
        child_tools = _assemble_profiled_tools(
            base_tools,
            sub_profile,
            auto=auto,
            sub_skills=sub_skills,
            max_skill_body_bytes=max_skill_body_bytes,
        )
        system_prompt = _assemble_profiled_prompt(
            sub_profile,
            child_tools,
            sub_skills,
            cwd=eff_cwd,
            root=eff_root,
            mode=mode,
        )
        profile_id = str(sub_profile.id)
    else:
        child_gate = compose_before_tool_call(child_gate, main_before_tool_call)
        child_tools = [tool for tool in base_tools if child_allowed(tool, auto=auto)]
        system_prompt = _append_ssh_hosts_prompt(
            _default_child_system_prompt(child_tools), child_tools
        )
        profile_id = ""

    return ChildSpec(
        model=live_model,
        api_key=live_key,
        thinking=live_thinking,
        child_tools=child_tools,
        system_prompt=system_prompt,
        before_tool_call=child_gate,
        profile_id=profile_id,
        requested_tier=requested_tier,
        route_fallback=route_fallback,
    )
