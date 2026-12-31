"""Subagent runtime: child construction, dispatch, watchdog, and recorder."""

from __future__ import annotations

import contextlib
import contextvars
import time
from collections.abc import Awaitable, Callable
from typing import Any

from zenagent.agent.agent import Agent
from zenagent.agent.artifacts import ArtifactSink
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.context_pipeline import ContextPipeline
from zenagent.providers.catalog import Model
from zenagent.providers.registry import StreamFn
from zenagent.subagent.config import SubagentRuntimeConfig
from zenagent.subagent.registry import SubagentRun, envelope_text
from zenagent.subagent.store import SubagentStore
from zenagent.subagent.watchdog import SubagentWatchdog
from zenagent.types import (
    AssistantMessage,
    Message,
    TextContent,
    ToolCall,
    ToolResultMessage,
    Usage,
)
from zenagent.usage_hook import usage_scope

__all__ = [
    "CompactorFactory",
    "ObserverSource",
    "SubagentObserver",
    "construct_child",
    "run_child",
    "sanitize_resumed_messages",
]

_DEFAULT_LOOP_GUARD_THRESHOLD = 5
_DEFAULT_MAX_RESULT_BYTES = 40000
_WRITING_TOOLS = ("write_file", "edit_file")

_delegation_depth: contextvars.ContextVar[int] = contextvars.ContextVar(
    "subagent_delegation_depth", default=0
)

SubagentObserver = Callable[[str, str, dict[str, Any]], None]
ObserverSource = Callable[[], SubagentObserver | None]
CompactorFactory = Callable[
    [list[Message], Usage | None],
    Awaitable[list[Message] | None],
]


def _emit(
    get_observer: ObserverSource, call_id: str, kind: str, payload: dict[str, Any]
) -> None:
    observer = get_observer()
    if observer is None:
        return
    try:
        observer(call_id, kind, payload)
    except Exception:  # noqa: BLE001 - UI observer must never break a run
        return


def _progress_text(turn: int, tool: str, args: dict[str, Any]) -> str:
    preview = ""
    for value in args.values():
        if isinstance(value, str) and value.strip():
            preview = " " + value.strip().splitlines()[0][:60]
            break
    return f"turn {turn} · {tool}{preview}"


def _final_text(messages: list[Message]) -> str:
    for message in reversed(messages):
        if not isinstance(message, AssistantMessage):
            continue
        text = "\n".join(
            block.text
            for block in message.content
            if isinstance(block, TextContent) and block.text
        ).strip()
        if text:
            return text
    return ""


def _child_usage(messages: list[Message]) -> tuple[float, int]:
    cost = 0.0
    tokens = 0
    for message in messages:
        if not isinstance(message, AssistantMessage):
            continue
        usage = message.usage
        tokens += (
            usage.input
            + usage.output
            + usage.cache_read
            + usage.cache_write
        )
        cost += usage.cost.total
    return cost, tokens


def _files_touched(messages: list[Message]) -> list[str]:
    seen: dict[str, None] = {}
    for message in messages:
        if not isinstance(message, AssistantMessage):
            continue
        for block in message.content:
            if isinstance(block, ToolCall) and block.name in _WRITING_TOOLS:
                path = (block.arguments or {}).get("path")
                if isinstance(path, str) and path:
                    seen.setdefault(path)
    return list(seen)


def _model_ref(model: Any) -> str:
    if model is None:
        return ""
    provider = getattr(model, "provider", "") or ""
    model_id = getattr(model, "id", "") or ""
    if provider and model_id:
        return f"{provider}/{model_id}"
    return str(model_id)


def _status_for(child: Agent) -> str:
    termination = child.termination
    if termination == "aborted":
        return "aborted"
    if child.error_message or termination in ("error", "no_stream"):
        return "error"
    if termination in ("max_turns", "max_cost", "loop_detected"):
        return "truncated"
    return "ok"


def sanitize_resumed_messages(messages: list[Message]) -> list[Message]:
    """Close any dangling tool calls at the tail of a resumed transcript."""
    if not messages:
        return []
    result = list(messages)
    present_ids: set[str] = set()
    idx = len(result) - 1
    while idx >= 0 and isinstance(result[idx], ToolResultMessage):
        tr = result[idx]
        assert isinstance(tr, ToolResultMessage)
        present_ids.add(tr.tool_call_id)
        idx -= 1
    if idx >= 0 and isinstance(result[idx], AssistantMessage):
        assistant = result[idx]
        assert isinstance(assistant, AssistantMessage)
        now_ms = int(time.time() * 1000)
        for block in assistant.content:
            if isinstance(block, ToolCall) and block.id not in present_ids:
                result.append(
                    ToolResultMessage(
                        tool_call_id=block.id,
                        tool_name=block.name,
                        content=[
                            TextContent(
                                text="Interrupted before tool result was recorded."
                            )
                        ],
                        is_error=True,
                        timestamp=now_ms,
                    )
                )
    return result


class _SubagentRecorder:
    """Per-call side effects: transcript persistence, watchdog touch, observer."""

    _FORWARDED = frozenset(
        {
            "message_start",
            "message_update",
            "message_end",
            "tool_execution_start",
            "tool_execution_update",
            "tool_execution_end",
        }
    )
    _TOUCH_EVENTS = frozenset(
        {
            "message_start",
            "message_update",
            "tool_execution_start",
            "tool_execution_update",
            "tool_execution_end",
            "retry_attempt",
            "context_compacted",
        }
    )
    PROGRESS_INTERVAL = 0.1

    def __init__(
        self,
        *,
        store: SubagentStore,
        call_id: str,
        name: str,
        model: str,
        messages: Callable[[], list[Message]],
        on_update: Any,
        get_observer: ObserverSource,
        watchdog: SubagentWatchdog,
        delegation_depth: int = 0,
        resumed_from: str = "",
        profile_id: str = "",
        subagent_id: str = "",
        requested_tier: str = "",
        route_fallback: str = "",
    ) -> None:
        self._store = store
        self._call_id = call_id
        self._name = name
        self._model = model
        self._messages = messages
        self._on_update = on_update
        self._get_observer = get_observer
        self._watchdog = watchdog
        self._delegation_depth = delegation_depth
        self._resumed_from = resumed_from
        self._profile_id = profile_id
        self._subagent_id = subagent_id
        self._requested_tier = ""
        self._route_fallback = ""
        self._turn = 0
        self._last_progress = 0.0
        self._started_monotonic = time.monotonic()
        self._last_tool = ""
        self._finished = False

    def start(self) -> None:
        self._store.begin(
            self._call_id,
            self._name,
            self._model,
            delegation_depth=self._delegation_depth,
            resumed_from=self._resumed_from,
            profile=self._profile_id,
            tier=self._requested_tier,
            route_fallback=self._route_fallback,
        )
        _emit(
            self._get_observer,
            self._call_id,
            "start",
            {
                "name": self._name,
                "model": self._model,
                "subagent_id": self._subagent_id,
                "resumed_from": self._resumed_from,
                "profile_id": self._profile_id,
                **(
                    {"requested_tier": self._requested_tier}
                    if self._requested_tier
                    else {}
                ),
                **(
                    {"route_fallback": self._route_fallback}
                    if self._route_fallback
                    else {}
                ),
            },
        )

    def on_event(self, event: Any) -> None:
        kind = event.type
        if kind in self._TOUCH_EVENTS:
            self._watchdog.touch()
        if kind == "message_end":
            self._turn += 1
            self._store.append(self._call_id, self._messages())
        elif kind == "tool_execution_start":
            self._last_tool = _progress_text(
                max(1, self._turn), str(event.tool_name or "tool"), event.args or {}
            )
            self._push_progress(event)
            self._store.append(self._call_id, self._messages())
        elif kind == "tool_execution_end":
            self._store.append(self._call_id, self._messages())
        elif kind == "context_compacted":
            notice = getattr(event, "compaction", None)
            current = self._messages()
            self._store.record_compaction(
                self._call_id,
                current,
                dropped=notice.dropped_messages if notice is not None else 0,
                before=notice.before_messages if notice is not None else len(current),
                after=notice.after_messages if notice is not None else len(current),
            )
        if kind in self._FORWARDED:
            _emit(self._get_observer, self._call_id, "event", {"event": event})

    def snapshot(self) -> dict[str, Any]:
        messages = self._messages()
        cost, tokens = _child_usage(messages)
        elapsed_ms = int((time.monotonic() - self._started_monotonic) * 1000)
        return {
            "turns": self._turn,
            "duration_ms": elapsed_ms,
            "last_tool": self._last_tool,
            "last_text": _final_text(messages)[:400],
            "cost": cost,
            "tokens": tokens,
            "winding_down": (
                self._watchdog.winding_down if self._watchdog is not None else False
            ),
            "transcript": self._store.path_for(self._call_id) or "",
        }

    def finish(
        self,
        *,
        status: str,
        duration_ms: int,
        cost: float,
        tokens: int,
        worktree_used: bool = False,
        worktree_path: str = "",
        worktree_branch: str = "",
        worktree_base_sha: str = "",
    ) -> None:
        if self._finished:
            return
        self._finished = True
        self._store.append(self._call_id, self._messages())
        self._store.finish(
            self._call_id,
            status=status,
            duration_ms=duration_ms,
            cost=cost,
            tokens=tokens,
            worktree_used=worktree_used,
            worktree_path=worktree_path,
            worktree_branch=worktree_branch,
            worktree_base_sha=worktree_base_sha,
        )
        _emit(
            self._get_observer,
            self._call_id,
            "end",
            {
                "name": self._name,
                "subagent_id": self._subagent_id,
                "status": status,
                "duration_ms": duration_ms,
                "cost": cost,
                "tokens": tokens,
            },
        )

    def finish_cancelled(self, run: SubagentRun | None = None) -> dict[str, Any]:
        messages = self._messages()
        cost, tokens = _child_usage(messages)
        turns = sum(
            1 for message in messages if isinstance(message, AssistantMessage)
        )
        duration_ms = int((time.monotonic() - self._started_monotonic) * 1000)
        self.finish(
            status="aborted",
            duration_ms=duration_ms,
            cost=cost,
            tokens=tokens,
            worktree_used=run.worktree_used if run is not None else False,
            worktree_path=run.worktree_path if run is not None else "",
            worktree_branch=run.worktree_branch if run is not None else "",
            worktree_base_sha=run.worktree_base_sha if run is not None else "",
        )
        return {
            "duration_ms": duration_ms,
            "cost": cost,
            "tokens": tokens,
            "turns": turns,
        }

    def _push_progress(self, event: Any) -> None:
        if self._on_update is None:
            return
        now = time.monotonic()
        if now - self._last_progress < self.PROGRESS_INTERVAL:
            return
        self._last_progress = now
        line = _progress_text(
            max(1, self._turn), str(event.tool_name or "tool"), event.args or {}
        )
        with contextlib.suppress(Exception):
            self._on_update(ToolResultAgent(content=[TextContent(text=line)]))


def _resolve_outcome(
    child: Agent,
    watchdog: SubagentWatchdog,
    run: SubagentRun | None,
    failure: str,
) -> tuple[str, str]:
    status = _status_for(child)
    wd_reason = watchdog.stop_reason
    if (
        (wd_reason in ("idle_timeout", "timeout") and status == "aborted")
        or (wd_reason == "timeout_wind_down" and status == "ok")
    ):
        status = "truncated"
    if failure and status == "ok":
        status = "error"

    termination = child.termination or ""
    reason = ""
    if wd_reason:
        reason = wd_reason
    elif status == "truncated":
        reason = termination
    elif run is not None and run.stop_requested and status == "aborted":
        reason = "killed"
    return status, reason


def _wire_run_hooks(
    run: SubagentRun,
    child: Agent,
    recorder: _SubagentRecorder,
    watchdog: SubagentWatchdog,
    observer_src: ObserverSource,
    call_id: str,
) -> None:
    run._stop = child.abort
    run._abort_sink = lambda: recorder.finish_cancelled(run)
    run._snapshot = recorder.snapshot

    def _steer_child(message: str) -> None:
        child.steer(message)
        watchdog.touch()
        _emit(observer_src, call_id, "steer", {"message": message})

    run._steer = _steer_child


async def run_child(
    *,
    child: Agent,
    prompt_body: str,
    name: str,
    call_id: str,
    store: SubagentStore,
    started: float,
    config: SubagentRuntimeConfig,
    on_update: Any,
    get_observer: ObserverSource | None = None,
    run: SubagentRun | None = None,
    delegation_depth: int | None = None,
    resumed_from: str = "",
    profile_id: str = "",
    requested_tier: str = "",
    route_fallback: str = "",
) -> tuple[str, dict[str, Any]]:
    """Run one subagent child with watchdog, transcript recording, and envelope."""
    observer_src: ObserverSource = get_observer or (lambda: None)
    subagent_id = run.subagent_id if run is not None else ""
    depth = (
        delegation_depth
        if delegation_depth is not None
        else _delegation_depth.get() + 1
    )
    watchdog = SubagentWatchdog(
        idle_timeout_s=float(config.idle_timeout_s),
        wall_timeout_s=float(config.timeout_s),
        wind_down_grace_s=float(config.wind_down_grace_s),
        on_steer=child.steer,
        on_abort=child.abort,
        on_wind_down=lambda: _emit(
            observer_src,
            call_id,
            "wind_down",
            {"subagent_id": subagent_id},
        ),
    )
    recorder = _SubagentRecorder(
        store=store,
        call_id=call_id,
        name=name,
        model=_model_ref(child.model),
        messages=lambda: child.messages,
        on_update=on_update,
        get_observer=observer_src,
        watchdog=watchdog,
        delegation_depth=depth,
        resumed_from=resumed_from,
        profile_id=profile_id,
        subagent_id=subagent_id,
        requested_tier=requested_tier,
        route_fallback=route_fallback,
    )
    recorder.start()
    child.subscribe(recorder.on_event)
    if run is not None:
        _wire_run_hooks(run, child, recorder, watchdog, observer_src, call_id)

    depth_token = _delegation_depth.set(depth)
    failure = ""
    watchdog.start()
    try:
        with usage_scope(source="subagent"):
            await child.prompt(prompt_body)
    except Exception as exc:  # noqa: BLE001 - child crash must not kill parent
        failure = f"{type(exc).__name__}: {exc}"
    finally:
        _delegation_depth.reset(depth_token)
        await watchdog.stop()

    duration_ms = round((time.monotonic() - started) * 1000)
    status, reason = _resolve_outcome(child, watchdog, run, failure)
    output = _final_text(child.messages)
    cost, tokens = _child_usage(child.messages)
    error = failure or child.error_message or ""
    turns = sum(
        1 for message in child.messages if isinstance(message, AssistantMessage)
    )
    text = envelope_text(
        name,
        status,
        duration_ms,
        cost,
        tokens,
        output,
        error,
        subagent_id=subagent_id,
        call_id=call_id,
        reason=reason,
        turns=turns,
    )
    wt_used = run.worktree_used if run is not None else False
    wt_path = run.worktree_path if run is not None else ""
    wt_branch = run.worktree_branch if run is not None else ""
    wt_sha = run.worktree_base_sha if run is not None else ""
    recorder.finish(
        status=status,
        duration_ms=duration_ms,
        cost=cost,
        tokens=tokens,
        worktree_used=wt_used,
        worktree_path=wt_path,
        worktree_branch=wt_branch,
        worktree_base_sha=wt_sha,
    )
    details: dict[str, Any] = {
        "subagent_id": subagent_id,
        "call_id": call_id,
        "name": name,
        "status": status,
        "duration_ms": duration_ms,
        "cost": cost,
        "tokens": tokens,
        "model": _model_ref(child.model),
        "termination": child.termination,
        "reason": reason,
        "turns": turns,
        "error": error,
        "files_touched": _files_touched(child.messages),
        "delegation_depth": depth,
        "resumed_from": resumed_from,
        "profile_id": profile_id,
        "worktree_used": wt_used,
        "worktree_path": wt_path,
        "worktree_branch": wt_branch,
        "worktree_base_sha": wt_sha,
        "subagent_cost": cost,
        "subagent_tokens": tokens,
        **({"requested_tier": requested_tier} if requested_tier else {}),
        **({"route_fallback": route_fallback} if route_fallback else {}),
    }
    return text, details


def construct_child(
    *,
    model: Model,
    api_key: str,
    thinking: str | None,
    stream_fn: StreamFn | None,
    system_prompt: str,
    child_tools: list[AgentTool],
    artifact_sink: ArtifactSink | None,
    before_tool_call: Callable[..., Any] | None,
    session_id: str | None = None,
    retries: int = 0,
    loop_guard_threshold: int = _DEFAULT_LOOP_GUARD_THRESHOLD,
    max_result_bytes: int = _DEFAULT_MAX_RESULT_BYTES,
    compact_context: CompactorFactory | None = None,
    messages: list[Message] | None = None,
) -> Agent:
    """Construct a child ``Agent`` with context guard, limits, and compaction."""
    guard = ContextPipeline(model.context_window, api=model.api)
    child = Agent(
        model=model,
        system_prompt=system_prompt,
        tools=list(child_tools),
        api_key=api_key,
        thinking=thinking,
        stream_fn=stream_fn,
        transform_context=guard.transform,
        artifact_sink=artifact_sink,
        before_tool_call=before_tool_call,
        session_id=session_id,
        retries=retries,
        loop_guard_threshold=loop_guard_threshold,
        max_result_bytes=max_result_bytes,
        compact_context=compact_context,
        messages=messages,
    )
    child.subscribe(guard.on_event)
    return child
