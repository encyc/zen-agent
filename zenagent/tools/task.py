"""The ``task`` tool surface: delegate a self-contained job to a child agent.

Why a child ``Agent`` instead of more tool calls in the parent transcript: the
sub-run's intermediate reads/searches are noise the parent does not need. The
child owns its own transcript and context guard, the parent only receives the
final envelope (plus token/cost accounting).

The machinery behind this tool — child construction, the dispatch runner
(watchdog/recorder/envelope), the background registry, the child tool policy —
lives in :mod:`zenagent.agent.subagents_runtime`. This module is the AgentTool
face: it validates the model's arguments, resolves the per-dispatch live
values, frames the child's prompt, and wraps the runner's result.

Deliberately the *minimal* slice of omp's task tool: synchronous single spawn,
no worktrees, no async jobs, no structured-output schemas, no recursion (the
child never gets ``task`` back). Those are v0.5+ features.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zenagent.agent.artifacts import ArtifactSink
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.agent.subagents import SubagentLimits, SubagentStore
from zenagent.agent.subagents_runtime import (
    ObserverSource,
    _live,
    child_allowed,
    construct_child,
    get_task_manager,
    run_child,
)
from zenagent.agent.task_registry import envelope_text
from zenagent.agent.worktree_iso import (
    WorktreeError,
    WorktreeLease,
    create_isolated_worktree,
    finalize_isolated_worktree,
)
from zenagent.config import DEFAULT_TASK_TIMEOUT_S
from zenagent.prompts import render, tool_description
from zenagent.prompts.registry import read_block
from zenagent.providers.catalog import Model
from zenagent.providers.registry import StreamFn
from zenagent.skills import build_skill_tool, skills_prompt_index
from zenagent.types import TextContent

__all__ = [
    "TaskTool",
    "build_task_tool",
]

_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")


def _noop_bind(_session_path) -> None:
    return None


@dataclass
class TaskTool(AgentTool):
    """The ``task`` tool plus the session-rebinding hook the runtime uses."""

    bind_session: Callable = _noop_bind


def _wrap_worktree_gate(
    parent_gate: Callable | None, worktree_root: Path
) -> Callable:
    """Contain child file writes inside ``worktree_root`` before consulting parent gate."""
    root = worktree_root.resolve()
    write_tools = frozenset({"write_file", "edit_file"})

    async def _gate(tool_call, args: dict, tool: AgentTool | None = None):
        effective_args = args
        if isinstance(args, dict) and "path" in args and isinstance(args.get("path"), str):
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
                if tool_name in write_tools and not resolved.is_relative_to(root):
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


def build_task_tool(
    *,
    model: Model | Callable[[], Model],
    base_tools: Sequence[AgentTool],
    api_key: str | Callable[[], str] = "",
    stream_fn: StreamFn | None = None,
    thinking: str | Callable[[], str | None] | None = None,
    timeout_s: int = DEFAULT_TASK_TIMEOUT_S,
    live_tools: Callable[[], Sequence[AgentTool]] | None = None,
    mode: str | Callable[[], str | None] | None = None,
    resolve_model: Callable[[str], tuple[Model, str]] | None = None,
    session_id_for: Callable[[Model], str | None] | None = None,
    artifact_sink: ArtifactSink | None = None,
    session_path: Path | None = None,
    limits: SubagentLimits | None = None,
    before_tool_call: Callable | None = None,
    get_observer: ObserverSource | None = None,
    run_sink: object | None = None,
    cwd: Path | Callable[[], Path] | None = None,
    rebind_tools: Callable[[Sequence[AgentTool], Path], Sequence[AgentTool]] | None = None,
    subagent_profiles: Mapping[str, Any] | None = None,
    session_skills: Callable[[], Sequence[Any]] | None = None,
    main_before_tool_call: Callable | None = None,
    root: Path | Callable[[], Path] | None = None,
    max_skill_body_bytes: int | None = None,
) -> TaskTool:
    """Build the per-run ``task`` tool (the child uses the parent's model).

    ``model``/``api_key``/``thinking`` may be callables: the child must follow
    the parent Agent's live values, or a ``/model`` switch would keep running
    subagents on the provider selected at bootstrap. ``live_tools`` and
    ``mode`` are the same kind of live getter: the child's toolset is resolved
    per dispatch from the parent's current active set and permission mode, so
    MCP refreshes and ``/mode`` switches apply to the next spawn. A ``model``
    argument resolves through ``resolve_model`` (catalog + api key) and, when
    present, overrides the parent's model for that child — thinking follows
    the resolved model's ``reasoning`` flag. ``session_id_for`` maps each
    dispatch's resolved model to the child's gateway session id (the parent
    never shares its own: a child is its own session), so gateways that route
    on one — opencode-go — accept child requests; ``None`` leaves the child
    without an id, which only non-routing providers accept. ``timeout_s`` and
    ``limits`` come
    from ``[task]`` in config.toml
    (``zenagent.config``); ``timeout_s <= 0`` disables the wall-clock watchdog.
    ``before_tool_call`` is the parent's harness gate: every child tool call
    consults it, so deny patterns and command policy reach subagents too
    (``None`` means no gate). A child has no user channel, so the gate can only
    allow or refuse there — it never prompts.
    ``run_sink`` optionally observes each dispatch (``start``/``finish``) so the
    app layer can put children in the run ledger without the tool knowing it.
    """
    store = SubagentStore(session_path, limits)
    #: Current session path (bind_session rebinds it); a background child
    #: pins its own store at dispatch, so later rebinds never touch it.
    session_cell = {"path": session_path}

    def _bind_session(path) -> None:
        session_cell["path"] = path
        store.bind_session(path)

    async def _dispatch_child(*, lease: WorktreeLease | None = None, **kwargs):
        """Run one child with an optional start/finish observer and worktree."""
        start = getattr(run_sink, "start", None)
        handle = start(kwargs["name"]) if start is not None else None
        details = None
        failure = ""
        try:
            text, details = await run_child(**kwargs)
            if lease is not None:
                settled = await finalize_isolated_worktree(lease)
                if settled.kept:
                    details = dict(details)
                    details["worktree_path"] = str(settled.path)
                    if settled.branch:
                        details["worktree_branch"] = settled.branch
                    if settled.changed_files:
                        details["worktree_files"] = settled.changed_files
                    if settled.diff_stat:
                        details["worktree_diff_stat"] = settled.diff_stat
                    extra = f"\n\n[worktree preserved at {settled.path}"
                    if settled.branch:
                        extra += f" (branch {settled.branch})"
                    extra += "]"
                    if settled.diff_stat:
                        extra += f"\n{settled.diff_stat}"
                    text += extra
                else:
                    details = dict(details)
                    details["worktree_cleaned"] = True
            return text, details
        except asyncio.CancelledError:
            if lease is not None:
                with contextlib.suppress(Exception):
                    await asyncio.shield(finalize_isolated_worktree(lease))
            raise
        except BaseException as exc:
            failure = f"{type(exc).__name__}: {exc}"
            if lease is not None:
                with contextlib.suppress(Exception):
                    await asyncio.shield(finalize_isolated_worktree(lease))
            raise
        finally:
            finish = getattr(run_sink, "finish", None)
            if finish is not None:
                # Observability must not break a child.
                with contextlib.suppress(Exception):
                    finish(handle, details, failure)

    async def execute(
        tool_call_id: str, args: dict, abort=None, on_update=None
    ) -> ToolResultAgent:
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return ToolResultAgent(
                content=[TextContent(text="prompt is required and must not be empty")],
                is_error=True,
                error_kind="invalid_arguments",
            )
        raw_profile = args.get("profile")
        profile_name = str(raw_profile).strip() if raw_profile is not None else ""
        sub_profile = None
        if profile_name:
            if not subagent_profiles or profile_name not in subagent_profiles:
                allowed_profiles = ", ".join(sorted(subagent_profiles or {})) or "(none)"
                return ToolResultAgent(
                    content=[TextContent(
                        text=f"unknown subagent profile {profile_name!r}; available: {allowed_profiles}"
                    )],
                    is_error=True,
                    error_kind="invalid_arguments",
                )
            sub_profile = subagent_profiles[profile_name]

        raw_name = str(args.get("name") or (sub_profile.id if sub_profile is not None else "task")).strip() or "task"
        name = _SAFE_NAME.sub("_", raw_name)[:32]
        async_flag = bool(args.get("async"))
        prompt_body = f"[task: {name}]\n{prompt}"
        started = time.monotonic()
        # Freeze at dispatch: live values resolve HERE, once — a background
        # child keeps this toolset/mode/model even if the session moves on.
        live_model = _live(model)
        live_key = _live(api_key)
        live_thinking = _live(thinking)
        model_arg = str(args.get("model") or "").strip()
        effective_model_ref = model_arg or (
            str(sub_profile.model_override).strip()
            if sub_profile is not None and sub_profile.model_override
            else ""
        )
        if effective_model_ref:
            # Per-dispatch override: fail fast before any child runs, and let
            # thinking follow the resolved model, not the parent session's.
            if resolve_model is None:
                return ToolResultAgent(
                    content=[TextContent(
                        text="the model parameter is not available in this build"
                    )],
                    is_error=True,
                    error_kind="invalid_arguments",
                )
            try:
                live_model, live_key = resolve_model(effective_model_ref)
            except ValueError as exc:
                return ToolResultAgent(
                    content=[TextContent(text=str(exc))],
                    is_error=True,
                    error_kind="invalid_arguments",
                )
            live_thinking = "high" if live_model.reasoning else "off"
        if (
            sub_profile is not None
            and sub_profile.thinking_override is not None
            and not model_arg
        ):
            live_thinking = sub_profile.thinking_override
        # The child's session id follows the dispatch's resolved model, frozen
        # here like the model itself — a background child keeps both even if
        # the session moves on.
        child_session_id = (
            session_id_for(live_model) if session_id_for is not None else None
        )
        available = _live(live_tools) if live_tools is not None else base_tools
        parent_mode = _live(mode) or ""
        auto = parent_mode == "auto"
        worktree_flag = bool(args.get("worktree"))
        lease: WorktreeLease | None = None
        child_gate = before_tool_call
        if worktree_flag and auto:
            repo_cwd = _live(cwd) if cwd is not None else Path.cwd()
            try:
                lease = await create_isolated_worktree(Path(repo_cwd), label=name)
            except WorktreeError as exc:
                return ToolResultAgent(
                    content=[TextContent(text=str(exc))],
                    is_error=True,
                    error_kind="worktree_error",
                )
        handed_off = False
        try:
            if lease is not None:
                if rebind_tools is not None:
                    available = rebind_tools(available, lease.path)
                child_gate = _wrap_worktree_gate(before_tool_call, lease.path)
                prompt_body = (
                    f"[task: {name} | isolated worktree: {lease.path}]\n"
                    f"You are running inside an isolated Git worktree at {lease.path}.\n"
                    f"{prompt}"
                )
            if sub_profile is not None:
                from zenagent.app.agent_profile import PromptBuildContext
                from zenagent.app.permissions import compose_before_tool_call

                child_gate = compose_before_tool_call(
                    child_gate, sub_profile.before_tool_call
                )
                allow_skill_tool = bool(
                    sub_profile.skills
                    and (
                        sub_profile.tools_allow is None
                        or "read_skill" in sub_profile.tools_allow
                    )
                )
                if sub_profile.tools_allow is not None:
                    candidates = [
                        tool for tool in available if tool.name in sub_profile.tools_allow
                    ]
                else:
                    candidates = list(available)
                by_name = {tool.name: tool for tool in candidates}
                for extra in sub_profile.extra_tools:
                    by_name[extra.name] = extra
                sub_skills: list[Any] = []
                if allow_skill_tool and session_skills is not None:
                    all_skills = list(session_skills())
                    if sub_profile.skill_filter is not None:
                        sub_skills = [s for s in all_skills if sub_profile.skill_filter(s)]
                    else:
                        sub_skills = all_skills
                if allow_skill_tool and sub_skills:
                    by_name["read_skill"] = (
                        build_skill_tool(sub_skills, max_body_bytes=max_skill_body_bytes)
                        if max_skill_body_bytes is not None
                        else build_skill_tool(sub_skills)
                    )
                else:
                    sub_skills = []
                    by_name.pop("read_skill", None)
                child_tools = [
                    tool for tool in by_name.values() if child_allowed(tool, auto=auto)
                ]
                eff_cwd = lease.path if lease is not None else (_live(cwd) if cwd is not None else Path.cwd())
                eff_root = _live(root) if root is not None else eff_cwd
                if sub_profile.system_prompt_builder is not None:
                    child_system_prompt = sub_profile.system_prompt_builder(
                        PromptBuildContext(
                            cwd=Path(eff_cwd),
                            root=Path(eff_root),
                            tool_names=tuple(t.name for t in child_tools),
                            mode=parent_mode or "ask",
                            profile_id=sub_profile.id,
                            is_subagent=True,
                        )
                    )
                else:
                    child_system_prompt = render(
                        read_block("task_child_system"),
                        {
                            "child_tools": ", ".join(tool.name for tool in child_tools) or "(none)",
                        },
                    )
                if allow_skill_tool and sub_skills:
                    skill_block = skills_prompt_index(sub_skills)
                    if skill_block:
                        child_system_prompt = f"{child_system_prompt}\n\n{skill_block}"
                if sub_profile.extra_prompt and sub_profile.extra_prompt.strip():
                    child_system_prompt = (
                        f"{child_system_prompt}\n\n{sub_profile.extra_prompt.strip()}"
                    )
            else:
                if main_before_tool_call is not None:
                    from zenagent.app.permissions import compose_before_tool_call

                    child_gate = compose_before_tool_call(
                        child_gate, main_before_tool_call
                    )
                child_tools = [tool for tool in available if child_allowed(tool, auto=auto)]
                child_system_prompt = render(
                    read_block("task_child_system"),
                    {
                        "child_tools": ", ".join(tool.name for tool in child_tools) or "(none)",
                    },
                )

            if async_flag:
                if abort is not None and abort.aborted:
                    return ToolResultAgent(
                        content=[TextContent(
                            text=envelope_text(name, "aborted", 0, 0.0, 0, "", "aborted before start")
                        )],
                        details={
                            "name": name,
                            "status": "aborted",
                            "duration_ms": 0,
                            "cost": 0.0,
                            "tokens": 0,
                            "model": live_model.id,
                        },
                    )
                child = construct_child(
                    model=live_model,
                    api_key=live_key,
                    thinking=live_thinking,
                    stream_fn=stream_fn,
                    system_prompt=child_system_prompt,
                    child_tools=child_tools,
                    artifact_sink=artifact_sink,
                    before_tool_call=child_gate,
                    session_id=child_session_id,
                )
                run = get_task_manager().start(
                    tool_call_id,
                    name,
                    live_model.id,
                    lambda run: _dispatch_child(
                        lease=lease,
                        child=child,
                        prompt_body=prompt_body,
                        name=name,
                        call_id=tool_call_id,
                        store=SubagentStore(session_cell["path"], limits),
                        started=started,
                        timeout_s=timeout_s,
                        on_update=on_update,
                        get_observer=get_observer,
                        run=run,
                    ),
                )
                handed_off = True
                text = (
                    f"task {run.task_id} dispatched ({name}); call wait with "
                    f'job_id="{run.task_id}" to collect the envelope, or '
                    f'action="kill" to stop it.'
                )
                return ToolResultAgent(
                    content=[TextContent(text=text)],
                    details={
                        "task_id": run.task_id,
                        "name": name,
                        "dispatched": True,
                        "model": live_model.id,
                        **({"profile": sub_profile.id} if sub_profile is not None else {}),
                    },
                )

            child = construct_child(
                model=live_model,
                api_key=live_key,
                thinking=live_thinking,
                stream_fn=stream_fn,
                system_prompt=child_system_prompt,
                child_tools=child_tools,
                artifact_sink=artifact_sink,
                before_tool_call=child_gate,
                session_id=child_session_id,
            )

            abort_task: asyncio.Task | None = None
            if abort is not None:
                if abort.aborted:
                    return ToolResultAgent(
                        content=[TextContent(
                            text=envelope_text(name, "aborted", 0, 0.0, 0, "", "aborted before start")
                        )],
                        details={
                            "name": name,
                            "status": "aborted",
                            "duration_ms": 0,
                            "cost": 0.0,
                            "tokens": 0,
                            "model": live_model.id,
                        },
                    )

                async def watch_abort() -> None:
                    await abort.wait()
                    child.abort()

                abort_task = asyncio.create_task(watch_abort())

            try:
                handed_off = True
                text, details = await _dispatch_child(
                    lease=lease,
                    child=child,
                    prompt_body=prompt_body,
                    name=name,
                    call_id=tool_call_id,
                    store=store,
                    started=started,
                    timeout_s=timeout_s,
                    on_update=on_update,
                    get_observer=get_observer,
                )
            finally:
                if abort_task is not None:
                    abort_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await abort_task

            if sub_profile is not None:
                details = {**details, "profile": sub_profile.id}
            return ToolResultAgent(content=[TextContent(text=text)], details=details)
        finally:
            if lease is not None and not handed_off:
                with contextlib.suppress(Exception):
                    await asyncio.shield(finalize_isolated_worktree(lease))

    properties: dict[str, Any] = {
        "prompt": {
            "type": "string",
            "description": "Self-contained instructions for the child.",
        },
        "name": {
            "type": "string",
            "description": "Short CamelCase label for the child (default task).",
        },
        "async": {
            "type": "boolean",
            "description": (
                "Dispatch in the background and return a task id at once; "
                "collect the envelope later with the wait tool."
            ),
        },
        "model": {
            "type": "string",
            "description": (
                "Model for this child as provider/model-id (a bare id "
                "is refused; the error names the close matches); "
                "omit it to use this session's live model."
            ),
        },
        "worktree": {
            "type": "boolean",
            "description": (
                "Run this child in an isolated temporary Git worktree so "
                "parallel edits do not touch the parent working tree."
            ),
        },
    }
    if subagent_profiles:
        profile_notes = "; ".join(
            f"{p.id}: {p.description or p.label or p.id}"
            for p in subagent_profiles.values()
        )
        properties["profile"] = {
            "type": "string",
            "enum": list(subagent_profiles.keys()),
            "description": f"Optional named subagent profile ({profile_notes}).",
        }

    return TaskTool(
        name="task",
        description=tool_description("task"),
        parameters={
            "type": "object",
            "properties": properties,
            "required": ["prompt"],
        },
        execution_mode="sequential",
        approval="read",
        execute=execute,
        bind_session=_bind_session,
    )
