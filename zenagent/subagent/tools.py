"""The ``subagent`` and ``subagent_control`` tool surfaces."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from zenagent.agent.active_run import current_id
from zenagent.agent.artifacts import ArtifactSink
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.prompts import tool_description
from zenagent.providers.catalog import Model
from zenagent.providers.registry import StreamFn
from zenagent.providers.router import VALID_TIERS, RouteDecision
from zenagent.subagent.config import SubagentRuntimeConfig
from zenagent.subagent.policy import assemble_child_spec
from zenagent.subagent.registry import (
    SubagentManager,
    SubagentRun,
    UnknownSubagentError,
    envelope_text,
    get_subagent_manager,
)
from zenagent.subagent.runtime import (
    CompactorFactory,
    ObserverSource,
    construct_child,
    run_child,
    sanitize_resumed_messages,
)
from zenagent.subagent.store import SubagentStore
from zenagent.subagent.worktree import (
    WorktreeError,
    WorktreeLease,
    create_isolated_worktree,
    finalize_isolated_worktree,
    reuse_isolated_worktree,
)
from zenagent.types import Message, TextContent

__all__ = [
    "SubagentTools",
    "build_subagent_tools",
]

_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")
_DEFAULT_WAIT_TIMEOUT_S = 120.0
_MIN_WAIT_TIMEOUT_S = 1.0
_MAX_WAIT_TIMEOUT_S = 600.0


@dataclass(frozen=True)
class SubagentTools:
    """The ``subagent`` and ``subagent_control`` tools plus session rebinding."""

    subagent: AgentTool
    control: AgentTool
    bind_session: Callable[[Path | None], None]


@dataclass(frozen=True)
class _ResumeTarget:
    call_id: str
    name: str
    model_id: str
    profile_id: str
    delegation_depth: int
    worktree_used: bool
    worktree_path: str
    worktree_branch: str
    worktree_base_sha: str
    messages: list[Message]


@dataclass(frozen=True)
class _WorktreePrep:
    lease: WorktreeLease | None = None
    readonly_root: Path | None = None
    notice: str = ""


def _live(value: Any) -> Any:
    return value() if callable(value) else value


def _error(text: str, *, error_kind: str = "invalid_arguments", **details: Any) -> ToolResultAgent:
    return ToolResultAgent(
        content=[TextContent(text=text)],
        details=details,
        is_error=True,
        error_kind=error_kind,
    )


def _elapsed(ms: int) -> str:
    seconds = max(0, int(ms) // 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes}m{seconds:02d}s" if minutes else f"{seconds}s"


def _model_ref(model: Any) -> str:
    if model is None:
        return ""
    provider = getattr(model, "provider", "") or ""
    model_id = getattr(model, "id", "") or ""
    if provider and model_id:
        return f"{provider}/{model_id}"
    return str(model_id)


def _resolve_resume_target(
    ref: str,
    manager: SubagentManager,
    store: SubagentStore,
    *,
    owner_id: str = "",
) -> _ResumeTarget | ToolResultAgent:
    scope = owner_id or None
    run = manager.find(ref, owner_id=scope)
    if run is not None:
        if run.status == "running":
            return _error(
                f"subagent {run.subagent_id!r} is still running; use "
                f"subagent_control(action='steer', id={run.subagent_id!r}, message=...) "
                "instead of resume."
            )
        loaded = store.load(run.call_id)
        if loaded is None:
            return _error(f"no transcript found for subagent {ref!r}")
        return _ResumeTarget(
            call_id=run.call_id,
            name=run.name,
            model_id=run.model_id,
            profile_id=run.profile_id,
            delegation_depth=run.delegation_depth,
            worktree_used=run.worktree_used,
            worktree_path=run.worktree_path,
            worktree_branch=run.worktree_branch,
            worktree_base_sha=run.worktree_base_sha,
            messages=sanitize_resumed_messages(loaded),
        )

    meta = store.meta(ref)
    if meta is not None:
        if meta.status == "running":
            return _error(
                f"subagent {ref!r} is still running; use "
                f"subagent_control(action='steer', id={ref!r}, message=...) "
                "instead of resume."
            )
        loaded = store.load(meta.call_id)
        if loaded is None:
            return _error(f"no transcript found for subagent {ref!r}")
        return _ResumeTarget(
            call_id=meta.call_id,
            name=meta.name,
            model_id=meta.model,
            profile_id=meta.profile,
            delegation_depth=meta.delegation_depth,
            worktree_used=meta.worktree_used,
            worktree_path=meta.worktree_path,
            worktree_branch=meta.worktree_branch,
            worktree_base_sha=meta.worktree_base_sha,
            messages=sanitize_resumed_messages(loaded),
        )

    known = ", ".join(manager.ids(owner_id=scope)) or "none"
    return _error(f"unknown subagent id {ref!r}; known subagents: {known}")


async def _prepare_worktree(
    *,
    name: str,
    auto: bool,
    worktree_arg: bool | None,
    repo_cwd: Path,
    resume_target: _ResumeTarget | None,
) -> _WorktreePrep | ToolResultAgent:
    if resume_target is None:
        if worktree_arg is True:
            if not auto:
                return _error(
                    "worktree=true requires auto permission mode",
                    error_kind="policy",
                )
            try:
                lease = await create_isolated_worktree(repo_cwd, label=name)
            except WorktreeError as exc:
                return _error(str(exc), error_kind="worktree_error")
            return _WorktreePrep(lease=lease)
        return _WorktreePrep()

    if resume_target.worktree_used:
        prev_path = Path(resume_target.worktree_path) if resume_target.worktree_path else None
        if prev_path is not None and prev_path.is_dir():
            if not auto:
                if worktree_arg is True:
                    return _error(
                        "worktree=true requires auto permission mode",
                        error_kind="policy",
                    )
                return _WorktreePrep(
                    readonly_root=prev_path,
                    notice=(
                        f"Resuming read-only in preserved isolated worktree at {prev_path}."
                    ),
                )
            if worktree_arg is False:
                return _WorktreePrep()
            try:
                lease = await reuse_isolated_worktree(
                    prev_path,
                    repo_root=repo_cwd,
                    label=name,
                    branch=resume_target.worktree_branch or None,
                    base_sha=resume_target.worktree_base_sha,
                )
            except WorktreeError as exc:
                return _error(str(exc), error_kind="worktree_error")
            return _WorktreePrep(lease=lease)

        if not auto:
            return _error(
                "previous isolated worktree no longer exists and cannot fall back "
                "to the main working tree outside auto mode",
                error_kind="policy",
            )
        if worktree_arg is False:
            return _WorktreePrep()
        try:
            lease = await create_isolated_worktree(repo_cwd, label=name)
        except WorktreeError as exc:
            return _error(str(exc), error_kind="worktree_error")
        return _WorktreePrep(
            lease=lease,
            notice=(
                "Previous isolated worktree no longer exists; a new isolated "
                f"worktree was created at {lease.path}."
            ),
        )

    if worktree_arg is True:
        if not auto:
            return _error(
                "worktree=true requires auto permission mode",
                error_kind="policy",
            )
        try:
            lease = await create_isolated_worktree(repo_cwd, label=name)
        except WorktreeError as exc:
            return _error(str(exc), error_kind="worktree_error")
        return _WorktreePrep(
            lease=lease,
            notice=f"Isolated worktree created at {lease.path}.",
        )
    return _WorktreePrep()


async def _finalize_lease(
    lease: WorktreeLease | None, text: str, details: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    if lease is None:
        return text, details
    settled = await finalize_isolated_worktree(lease)
    updated = dict(details)
    updated["worktree_used"] = True
    updated["worktree_base_sha"] = settled.base_sha
    if settled.kept:
        updated["worktree_path"] = str(settled.path)
        if settled.branch:
            updated["worktree_branch"] = settled.branch
        if settled.changed_files:
            updated["worktree_files"] = settled.changed_files
        if settled.diff_stat:
            updated["worktree_diff_stat"] = settled.diff_stat
        extra = f"\n\n[worktree preserved at {settled.path}"
        if settled.branch:
            extra += f" (branch {settled.branch})"
        extra += "]"
        if settled.diff_stat:
            extra += f"\n{settled.diff_stat}"
        return text + extra, updated
    updated["worktree_path"] = ""
    updated["worktree_branch"] = ""
    updated["worktree_cleaned"] = True
    return text, updated


def _stamp_run_worktree(run: SubagentRun, lease: WorktreeLease | None) -> None:
    if lease is None:
        return
    run.worktree_used = True
    run.worktree_path = str(lease.path)
    run.worktree_branch = lease.branch or ""
    run.worktree_base_sha = lease.base_sha


def _sync_settled_lease(
    run: SubagentRun,
    store: SubagentStore,
    call_id: str,
    settled: WorktreeLease,
) -> None:
    wt_path = str(settled.path) if settled.kept else ""
    wt_branch = (settled.branch or "") if settled.kept else ""
    run.worktree_used = True
    run.worktree_path = wt_path
    run.worktree_branch = wt_branch
    run.worktree_base_sha = settled.base_sha
    store.update_worktree_meta(
        call_id,
        worktree_used=True,
        worktree_path=wt_path,
        worktree_branch=wt_branch,
        worktree_base_sha=settled.base_sha,
    )


def _render_running_subagent(run: SubagentRun, waited_s: float) -> str:
    progress = run.progress()
    lines = [f"subagent {run.subagent_id} still running after {waited_s:g}s: {run.name}"]
    stats: list[str] = []
    if progress.get("duration_ms") is not None:
        stats.append(_elapsed(int(progress["duration_ms"])))
    if progress.get("turns"):
        turns = int(progress["turns"])
        stats.append(f"{turns} turn" if turns == 1 else f"{turns} turns")
    if progress.get("tokens"):
        stats.append(f"{int(progress['tokens']):,} tokens")
    if progress.get("winding_down"):
        stats.append("winding down")
    if stats:
        lines.append("  " + " · ".join(stats))
    if progress.get("last_tool"):
        lines.append(f"  last tool: {progress['last_tool']}")
    last_text = " ".join(str(progress.get("last_text") or "").split())
    if last_text:
        lines.append(f"  last text: {last_text[:200]}")
    if progress.get("transcript"):
        lines.append(f"  transcript: {progress['transcript']}")
    lines.append(
        f"call subagent_control with id={run.subagent_id!r} to wait, steer, or kill"
    )
    return "\n".join(lines)


def _collect_run_result(run: SubagentRun, *, prefix: str = "") -> ToolResultAgent:
    details = dict(run.details)
    if run.spend_reported:
        details.pop("subagent_cost", None)
        details.pop("subagent_tokens", None)
    else:
        run.spend_reported = True
    text = f"{prefix}{run.envelope}" if prefix else run.envelope
    return ToolResultAgent(
        content=[TextContent(text=text)],
        details={"subagent_id": run.subagent_id, **details},
    )


def _control_list(manager: SubagentManager) -> ToolResultAgent:
    owner_id = current_id()
    runs = [
        run
        for run in manager.list()
        if not owner_id or run.run_id in (owner_id, "")
    ]
    if not runs:
        return ToolResultAgent(
            content=[TextContent(text="no subagents in this session")],
            details={"runs": []},
        )
    lines: list[str] = []
    rows: list[dict[str, Any]] = []
    for run in runs:
        prog = run.progress() if run.status == "running" else {}
        raw_dur = prog.get("duration_ms")
        duration_ms = int(
            raw_dur if raw_dur is not None else run.details.get("duration_ms", 0)
        )
        raw_turns = prog.get("turns")
        turns = int(
            raw_turns if raw_turns is not None else run.details.get("turns", 0)
        )
        last_tool = str(prog.get("last_tool") or "")
        summary = (
            f"{run.subagent_id} ({run.name}) [{run.status}] "
            f"{_elapsed(duration_ms)} · {turns} turns"
        )
        if last_tool:
            summary += f" · {last_tool}"
        lines.append(summary)
        rows.append(
            {
                "subagent_id": run.subagent_id,
                "call_id": run.call_id,
                "name": run.name,
                "status": run.status,
                "duration_ms": duration_ms,
                "turns": turns,
                "last_tool": last_tool,
            }
        )
    return ToolResultAgent(
        content=[TextContent(text="\n".join(lines))],
        details={"runs": rows},
    )


def _control_steer(
    manager: SubagentManager, ref: str | None, message: str
) -> ToolResultAgent:
    if not ref:
        return _error("action='steer' requires id")
    if not message:
        return _error("action='steer' requires non-empty message")
    try:
        run = manager.steer(ref, message, owner_id=current_id() or None)
    except UnknownSubagentError as exc:
        known = ", ".join(exc.known) or "none"
        return _error(
            f"unknown subagent id {exc.subagent_id!r}; known subagents: {known}",
            subagent_id=exc.subagent_id,
            known_subagent_ids=list(exc.known),
        )
    except ValueError as exc:
        return _error(
            f"{exc}; use subagent(resume={ref!r}, prompt=...) instead.",
            subagent_id=ref,
        )
    progress = run.progress()
    return ToolResultAgent(
        content=[
            TextContent(
                text=f"steered subagent {run.subagent_id} ({run.name})"
            )
        ],
        details={"subagent_id": run.subagent_id, "status": run.status, **progress},
    )


async def _control_kill(
    manager: SubagentManager, ref: str | None
) -> ToolResultAgent:
    if not ref:
        return _error("action='kill' requires id")
    try:
        run = await manager.kill(ref, owner_id=current_id() or None)
    except UnknownSubagentError as exc:
        known = ", ".join(exc.known) or "none"
        return _error(
            f"unknown subagent id {exc.subagent_id!r}; known subagents: {known}",
            subagent_id=exc.subagent_id,
            known_subagent_ids=list(exc.known),
        )
    if run.status == "running":
        return ToolResultAgent(
            content=[
                TextContent(
                    text=(
                        f"subagent {run.subagent_id} is still winding down: {run.name}\n"
                        f"call subagent_control again with id={run.subagent_id!r}"
                    )
                )
            ],
            details={"subagent_id": run.subagent_id, "name": run.name, "status": "running"},
        )
    return _collect_run_result(
        run, prefix=f"subagent {run.subagent_id} {run.status}: {run.name}\n"
    )


async def _control_wait(
    manager: SubagentManager, ref: str | None, timeout_s: float, abort: Any
) -> ToolResultAgent:
    wait_task = asyncio.create_task(
        manager.wait(ref, owner_id=current_id(), timeout_s=timeout_s)
    )
    aborted = False
    if abort is not None:
        abort_watch = asyncio.create_task(abort.wait())
        try:
            done, _ = await asyncio.wait(
                {wait_task, abort_watch}, return_when=asyncio.FIRST_COMPLETED
            )
            aborted = abort_watch in done and wait_task not in done
        finally:
            abort_watch.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await abort_watch
            if aborted and not wait_task.done():
                wait_task.cancel()
    if aborted:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await wait_task
        known_ids = manager.ids(owner_id=current_id() or None)
        known = ", ".join(known_ids) or "none"
        return ToolResultAgent(
            content=[
                TextContent(
                    text=(
                        "aborted while waiting: background subagents keep running; "
                        f"call subagent_control again to collect (known: {known})"
                    )
                )
            ],
            details={"aborted": True, "subagent_ids": known_ids},
        )
    try:
        run = await wait_task
    except UnknownSubagentError as exc:
        known = ", ".join(exc.known) or "none"
        return _error(
            f"unknown subagent id {exc.subagent_id!r}; known subagents: {known}",
            subagent_id=exc.subagent_id,
            known_subagent_ids=list(exc.known),
        )
    if run is None:
        return ToolResultAgent(
            content=[
                TextContent(
                    text="nothing to wait for: no background subagents are running"
                )
            ]
        )
    if run.status == "running":
        return ToolResultAgent(
            content=[TextContent(text=_render_running_subagent(run, timeout_s))],
            details={
                "subagent_id": run.subagent_id,
                "name": run.name,
                "status": "running",
                **run.progress(),
            },
        )
    return _collect_run_result(run)


async def _execute_control(
    _tool_call_id: str, args: dict[str, Any], abort: Any = None, _on_update: Any = None
) -> ToolResultAgent:
    action = str(args.get("action") or "wait").strip().lower()
    if action not in ("wait", "steer", "kill", "list"):
        return _error(
            f"unknown action {action!r}; expected wait, steer, kill, or list"
        )
    raw_id = args.get("id")
    ref = str(raw_id).strip() if raw_id is not None else ""
    target = ref or None
    manager = get_subagent_manager()

    if action == "list":
        return _control_list(manager)
    if action == "steer":
        return _control_steer(manager, target, str(args.get("message") or "").strip())
    if action == "kill":
        return await _control_kill(manager, target)

    raw_timeout = args.get("timeout_s")
    try:
        timeout_s = (
            _DEFAULT_WAIT_TIMEOUT_S if raw_timeout is None else float(raw_timeout)
        )
    except (TypeError, ValueError):
        return _error(f"timeout_s must be a number (got {raw_timeout!r})")
    timeout_s = min(max(timeout_s, _MIN_WAIT_TIMEOUT_S), _MAX_WAIT_TIMEOUT_S)
    return await _control_wait(manager, target, timeout_s, abort)


def _spawn_schema(subagent_profiles: Mapping[str, Any] | None) -> dict[str, Any]:
    profile_prop: dict[str, Any] = {
        "type": "string",
        "description": "Optional named subagent profile.",
    }
    if subagent_profiles:
        profile_prop["enum"] = sorted(subagent_profiles)
    return {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": "Self-contained instructions for the subagent.",
            },
            "name": {
                "type": "string",
                "description": "Short label (<= 32 chars) for UI and logs.",
            },
            "async": {
                "type": "boolean",
                "default": False,
                "description": "If true, return sub_N immediately and run in background.",
            },
            "model": {
                "type": "string",
                "description": "Optional model override (provider/model-id).",
            },
            "tier": {
                "type": "string",
                "enum": list(VALID_TIERS),
                "description": (
                    "Task difficulty tier for Provider Router (fast: simple "
                    "lookup/edit; balanced: standard coding/tests; strong: "
                    "complex refactor/debugging). Ignored if explicit model "
                    "is set or router is disabled."
                ),
            },
            "worktree": {
                "type": "boolean",
                "default": False,
                "description": "Run in an isolated Git worktree (requires auto mode).",
            },
            "profile": profile_prop,
            "resume": {
                "type": "string",
                "description": "Finished/aborted sub_N or call_id to continue.",
            },
        },
        "required": ["prompt"],
    }


def _control_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["wait", "steer", "kill", "list"],
                "default": "wait",
                "description": "Control action to perform.",
            },
            "id": {
                "type": "string",
                "description": "Target subagent id (sub_N or call_id).",
            },
            "message": {
                "type": "string",
                "description": "Steering message for action='steer'.",
            },
            "timeout_s": {
                "type": "number",
                "default": _DEFAULT_WAIT_TIMEOUT_S,
                "description": "Wait timeout in seconds (1-600, default 120).",
            },
        },
        "required": [],
    }


def _build_prompt_body(
    *,
    name: str,
    prompt: str,
    worktree_path: Path | None,
    notice: str,
) -> str:
    header = (
        f"[subagent: {name} | isolated worktree: {worktree_path}]"
        if worktree_path is not None
        else f"[subagent: {name}]"
    )
    parts = [header]
    if worktree_path is not None:
        parts.append(f"You are running inside an isolated Git worktree at {worktree_path}.")
    if notice:
        parts.append(notice)
    parts.append(prompt)
    return "\n".join(parts)


async def _watch_abort(abort: Any, child: Any) -> None:
    await abort.wait()
    child.abort()


def _route_meta(requested_tier: str, route_fallback: str) -> dict[str, str]:
    """Router provenance fields for run details (omitted when empty)."""
    meta: dict[str, str] = {}
    if requested_tier:
        meta["requested_tier"] = requested_tier
    if route_fallback:
        meta["route_fallback"] = route_fallback
    return meta


def _arg_tier(args: dict[str, Any]) -> str:
    return str(args.get("tier") or "").strip().lower()


def _resume_model_override(
    *,
    model_override: str,
    tier: str,
    resume_target: _ResumeTarget | None,
    live_parent_model: Model,
    live_parent_ref: str,
    resolve_model: Callable[[str], tuple[Model, str]] | None,
) -> str:
    """Explicit model > resume target model (unless a new tier was requested)."""
    if model_override or tier or resume_target is None:
        return model_override
    if not resume_target.model_id or resolve_model is None:
        return model_override
    same_model = (
        resume_target.model_id == live_parent_ref
        if "/" in resume_target.model_id
        else resume_target.model_id == getattr(live_parent_model, "id", "")
    )
    return model_override if same_model else resume_target.model_id


def _agent_tools(
    spawn: Callable[..., Any],
    control: Callable[..., Any],
    subagent_profiles: Mapping[str, Any] | None,
    bind_session: Callable[[Path | None], None],
) -> SubagentTools:
    subagent_tool = AgentTool(
        name="subagent",
        description=tool_description("subagent"),
        parameters=_spawn_schema(subagent_profiles),
        execute=spawn,
        approval="read",
        execution_mode="parallel",
        timeout_s=None,
    )
    control_tool = AgentTool(
        name="subagent_control",
        description=tool_description("subagent_control"),
        parameters=_control_schema(),
        execute=control,
        approval="read",
        execution_mode="sequential",
        timeout_s=None,
    )
    return SubagentTools(
        subagent=subagent_tool,
        control=control_tool,
        bind_session=bind_session,
    )


def build_subagent_tools(
    *,
    model: Model | Callable[[], Model],
    base_tools: Sequence[AgentTool],
    get_config: Callable[[], SubagentRuntimeConfig],
    api_key: str | Callable[[], str] = "",
    stream_fn: StreamFn | None = None,
    thinking: str | Callable[[], str | None] | None = None,
    live_tools: Callable[[], Sequence[AgentTool]] | None = None,
    mode: str | Callable[[], str | None] | None = None,
    resolve_model: Callable[[str], tuple[Model, str]] | None = None,
    route_model: Callable[..., RouteDecision] | None = None,
    session_id_for: Callable[[Model], str | None] | None = None,
    artifact_sink: ArtifactSink | None = None,
    session_path: Path | None = None,
    before_tool_call: Callable[..., Any] | None = None,
    get_observer: ObserverSource | None = None,
    run_sink: object | None = None,
    cwd: Path | Callable[[], Path] | None = None,
    rebind_tools: Callable[[Sequence[AgentTool], Path], Sequence[AgentTool]] | None = None,
    subagent_profiles: Mapping[str, Any] | None = None,
    session_skills: Callable[[], Sequence[Any]] | None = None,
    main_before_tool_call: Callable[..., Any] | None = None,
    root: Path | Callable[[], Path] | None = None,
    max_skill_body_bytes: int | None = None,
    compactor_factory: Callable[[Model, str], CompactorFactory | None]
    | CompactorFactory
    | None = None,
) -> SubagentTools:
    """Build the ``subagent`` and ``subagent_control`` tools with live config."""
    store = SubagentStore(session_path, get_config().limits)

    def _bind_session(path: Path | None) -> None:
        store.bind_session(path)

    async def _dispatch_child(
        *, lease: WorktreeLease | None, run: SubagentRun, **kwargs: Any
    ) -> tuple[str, dict[str, Any]]:
        start = getattr(run_sink, "start", None)
        handle = start(kwargs["name"]) if start is not None else None
        details: dict[str, Any] | None = None
        failure = ""
        _stamp_run_worktree(run, lease)
        try:
            text, details = await run_child(
                run=run,
                requested_tier=run.requested_tier,
                route_fallback=run.route_fallback,
                **kwargs,
            )
            text, details = await _finalize_lease(lease, text, details)
            if lease is not None:
                store.update_worktree_meta(
                    kwargs["call_id"],
                    worktree_used=bool(details.get("worktree_used", False)),
                    worktree_path=str(details.get("worktree_path") or ""),
                    worktree_branch=str(details.get("worktree_branch") or ""),
                    worktree_base_sha=str(details.get("worktree_base_sha") or ""),
                )
            return text, details
        except asyncio.CancelledError:
            if lease is not None:
                with contextlib.suppress(Exception):
                    settled_lease = await asyncio.shield(finalize_isolated_worktree(lease))
                    _sync_settled_lease(run, store, kwargs["call_id"], settled_lease)
            raise
        except BaseException as exc:
            failure = f"{type(exc).__name__}: {exc}"
            if lease is not None:
                with contextlib.suppress(Exception):
                    settled_lease = await asyncio.shield(finalize_isolated_worktree(lease))
                    _sync_settled_lease(run, store, kwargs["call_id"], settled_lease)
            raise
        finally:
            finish = getattr(run_sink, "finish", None)
            if finish is not None:
                with contextlib.suppress(Exception):
                    finish(handle, details, failure)

    def _resolve_compactor(live_model: Model, live_key: str) -> CompactorFactory | None:
        if compactor_factory is None:
            return None
        if inspect.iscoroutinefunction(compactor_factory):
            return cast(CompactorFactory, compactor_factory)
        builder = cast(Callable[[Model, str], CompactorFactory | None], compactor_factory)
        return builder(live_model, live_key)

    async def _execute_spawn(
        tool_call_id: str, args: dict[str, Any], abort: Any = None, on_update: Any = None
    ) -> ToolResultAgent:
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return _error("prompt is required and must not be empty")

        manager = get_subagent_manager()
        cfg = get_config()
        store._limits = cfg.limits

        resume_ref = str(args.get("resume") or "").strip()
        resume_target: _ResumeTarget | None = None
        if resume_ref:
            resolved = _resolve_resume_target(
                resume_ref, manager, store, owner_id=current_id()
            )
            if isinstance(resolved, ToolResultAgent):
                return resolved
            resume_target = resolved

        raw_profile = args.get("profile")
        profile_name = (
            str(raw_profile).strip()
            if raw_profile is not None
            else (resume_target.profile_id if resume_target is not None else "")
        )
        sub_profile = None
        if profile_name:
            if not subagent_profiles or profile_name not in subagent_profiles:
                allowed = ", ".join(sorted(subagent_profiles or {})) or "(none)"
                return _error(
                    f"unknown subagent profile {profile_name!r}; available: {allowed}"
                )
            sub_profile = subagent_profiles[profile_name]

        fallback_name = (
            resume_target.name
            if resume_target is not None and resume_target.name
            else (sub_profile.id if sub_profile is not None else "subagent")
        )
        raw_name = str(args.get("name") or fallback_name).strip() or "subagent"
        name = _SAFE_NAME.sub("_", raw_name)[:32]
        async_flag = bool(args.get("async"))
        started = time.monotonic()

        parent_mode = str(_live(mode) or "")
        auto = parent_mode == "auto"
        raw_worktree = args.get("worktree")
        worktree_arg = bool(raw_worktree) if raw_worktree is not None else None
        repo_cwd = Path(_live(cwd)) if cwd is not None else Path.cwd()

        prep = await _prepare_worktree(
            name=name,
            auto=auto,
            worktree_arg=worktree_arg,
            repo_cwd=repo_cwd,
            resume_target=resume_target,
        )
        if isinstance(prep, ToolResultAgent):
            return prep

        live_parent_model = _live(model)
        live_parent_ref = _model_ref(live_parent_model)
        tier = _arg_tier(args)
        model_override = _resume_model_override(
            model_override=str(args.get("model") or "").strip(),
            tier=tier,
            resume_target=resume_target,
            live_parent_model=live_parent_model,
            live_parent_ref=live_parent_ref,
            resolve_model=resolve_model,
        )

        available = _live(live_tools) if live_tools is not None else base_tools
        wt_root = prep.lease.path if prep.lease is not None else prep.readonly_root
        if wt_root is not None and rebind_tools is not None:
            available = rebind_tools(available, wt_root)

        try:
            spec = assemble_child_spec(
                model=live_parent_model,
                api_key=str(_live(api_key) or ""),
                thinking=_live(thinking),
                base_tools=available,
                auto=auto,
                mode=parent_mode,
                cwd=repo_cwd,
                root=Path(_live(root)) if root is not None else None,
                model_override=model_override,
                tier=tier,
                resolve_model=resolve_model,
                route_model=route_model,
                sub_profile=sub_profile,
                before_tool_call=before_tool_call,
                main_before_tool_call=main_before_tool_call,
                session_skills=session_skills,
                max_skill_body_bytes=max_skill_body_bytes,
                worktree_root=wt_root,
            )
        except ValueError as exc:
            if prep.lease is not None:
                with contextlib.suppress(Exception):
                    await finalize_isolated_worktree(prep.lease)
            return _error(str(exc))

        child_session_id = (
            session_id_for(spec.model) if session_id_for is not None else None
        )
        prompt_body = _build_prompt_body(
            name=name,
            prompt=prompt,
            worktree_path=wt_root,
            notice=prep.notice,
        )
        depth = resume_target.delegation_depth if resume_target is not None else None
        resumed_from = resume_target.call_id if resume_target is not None else ""
        prior_messages = (
            list(resume_target.messages) if resume_target is not None else None
        )

        if abort is not None and abort.aborted:
            if prep.lease is not None:
                with contextlib.suppress(Exception):
                    await finalize_isolated_worktree(prep.lease)
            return ToolResultAgent(
                content=[
                    TextContent(
                        text=envelope_text(
                            name, "aborted", 0, 0.0, 0, "", "aborted before start"
                        )
                    )
                ],
                details={
                    "name": name,
                    "status": "aborted",
                    "duration_ms": 0,
                    "cost": 0.0,
                    "tokens": 0,
                    "model": _model_ref(spec.model),
                },
            )

        child = construct_child(
            model=spec.model,
            api_key=spec.api_key,
            thinking=spec.thinking,
            stream_fn=stream_fn,
            system_prompt=spec.system_prompt,
            child_tools=spec.child_tools,
            artifact_sink=artifact_sink,
            before_tool_call=spec.before_tool_call,
            session_id=child_session_id,
            retries=cfg.retries,
            loop_guard_threshold=cfg.loop_guard_threshold,
            max_result_bytes=cfg.max_result_bytes,
            compact_context=_resolve_compactor(spec.model, spec.api_key),
            messages=prior_messages,
        )

        route_meta = _route_meta(spec.requested_tier, spec.route_fallback)
        if async_flag:
            run = manager.start(
                tool_call_id,
                name,
                _model_ref(spec.model),
                lambda r: _dispatch_child(
                    lease=prep.lease,
                    run=r,
                    child=child,
                    prompt_body=prompt_body,
                    name=name,
                    call_id=tool_call_id,
                    store=store,
                    started=started,
                    config=cfg,
                    on_update=on_update,
                    get_observer=get_observer,
                    delegation_depth=depth,
                    resumed_from=resumed_from,
                    profile_id=spec.profile_id,
                ),
                profile_id=spec.profile_id,
                delegation_depth=depth if depth is not None else 1,
                **route_meta,
            )
            return ToolResultAgent(
                content=[
                    TextContent(
                        text=(
                            f"subagent {run.subagent_id} dispatched ({name}); call "
                            f'subagent_control with id="{run.subagent_id}" to wait, '
                            "steer, or kill."
                        )
                    )
                ],
                details={
                    "subagent_id": run.subagent_id,
                    "name": name,
                    "dispatched": True,
                    "model": _model_ref(spec.model),
                    **({"profile": spec.profile_id} if spec.profile_id else {}),
                    **({"resumed_from": resumed_from} if resumed_from else {}),
                    **route_meta,
                },
            )

        run = manager.register_sync(
            tool_call_id,
            name,
            _model_ref(spec.model),
            profile_id=spec.profile_id,
            delegation_depth=depth if depth is not None else 1,
            **route_meta,
        )
        abort_task: asyncio.Task[None] | None = None
        if abort is not None:
            abort_task = asyncio.create_task(_watch_abort(abort, child))
        settled = False
        try:
            text, details = await _dispatch_child(
                lease=prep.lease,
                run=run,
                child=child,
                prompt_body=prompt_body,
                name=name,
                call_id=tool_call_id,
                store=store,
                started=started,
                config=cfg,
                on_update=on_update,
                get_observer=get_observer,
                delegation_depth=depth,
                resumed_from=resumed_from,
                profile_id=spec.profile_id,
            )
            manager.finish_sync(run, envelope=text, details=details)
            settled = True
            return ToolResultAgent(content=[TextContent(text=text)], details=details)
        except asyncio.CancelledError:
            if not settled:
                err_env = envelope_text(
                    name,
                    "aborted",
                    0,
                    0.0,
                    0,
                    "",
                    "cancelled",
                    subagent_id=run.subagent_id,
                    call_id=tool_call_id,
                )
                manager.finish_sync(
                    run,
                    envelope=err_env,
                    details={
                        "subagent_id": run.subagent_id,
                        "call_id": tool_call_id,
                        "name": name,
                        "status": "aborted",
                    },
                )
            raise
        except Exception as exc:
            if not settled:
                err_msg = f"{type(exc).__name__}: {exc}"
                err_env = envelope_text(
                    name,
                    "error",
                    0,
                    0.0,
                    0,
                    "",
                    err_msg,
                    subagent_id=run.subagent_id,
                    call_id=tool_call_id,
                )
                manager.finish_sync(
                    run,
                    envelope=err_env,
                    details={
                        "subagent_id": run.subagent_id,
                        "call_id": tool_call_id,
                        "name": name,
                        "status": "error",
                        "error": err_msg,
                    },
                )
            raise
        finally:
            if abort_task is not None:
                abort_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await abort_task

    return _agent_tools(_execute_spawn, _execute_control, subagent_profiles, _bind_session)
