"""The subagent runtime: child construction, dispatch, and the recorder.

Homes what the ``task`` tool delegates to: the child ``Agent`` construction
(capability ceiling, context guard), the synchronous dispatch runner (watchdog,
transcript recorder, envelope accounting), and the child-tool policy. The
background registry that ``wait`` reads — ``task_N`` runs, their live progress,
their envelope, and ``kill`` — lives in
:mod:`zenagent.agent.task_registry` and is re-exported here, so callers keep
importing from one place.

Lives under ``agent/`` because it is runtime machinery that happens to be
reached through a tool — the 2026-11-07 review called the tool module "a
subagent runtime wearing a tool costume". The tool surface (schema, argument
validation, prompt framing) stays in :mod:`zenagent.tools.task`.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import time
from collections.abc import Callable, Sequence

from zenagent.agent.agent import Agent
from zenagent.agent.artifacts import ArtifactSink
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.agent.subagents import SubagentStore
from zenagent.agent.task_registry import (
    KILL_GRACE_S,
    TASK_RUN_RETENTION,
    TaskManager,
    TaskRun,
    UnknownTaskError,
    close_task_manager,
    envelope_text,
    get_task_manager,
)
from zenagent.config import ContextGuard
from zenagent.providers.catalog import Model
from zenagent.providers.registry import StreamFn
from zenagent.types import AssistantMessage, TextContent, ToolCall
from zenagent.usage_hook import usage_scope

__all__ = [
    "KILL_GRACE_S",
    "TASK_RUN_RETENTION",
    "ObserverSource",
    "SubagentObserver",
    "TaskManager",
    "TaskRun",
    "UnknownTaskError",
    "child_allowed",
    "child_tool_names",
    "close_task_manager",
    "construct_child",
    "get_task_manager",
    "run_child",
]


#: Tools a child may never see, whatever the parent's mode: ``task`` (no
#: recursion), ``ask`` (the child has no user channel), ``wait`` (the parent
#: owns background jobs), ``todo`` and the ``memory`` family (shared session
#: state the child must not write behind the parent's back), ``checkpoint``/
#: ``rewind`` (time travel over the parent's transcript is the parent's call).
_CHILD_TOOL_DENYLIST = frozenset({"task", "ask", "wait", "todo", "rewind"})

#: Nesting depth of the currently dispatching child (main = 0). run_child
#: increments it for the transcript header and scopes the value to the
#: child's body with a token reset, so siblings and concurrent dispatches
#: cannot inherit it. ``task`` is denied to children today, so default-build
#: spawns are always depth 1; the variable keeps any other spawn path
#: (plugins, fleet) compounding correctly instead of flattening.
_delegation_depth: contextvars.ContextVar[int] = contextvars.ContextVar(
    "delegation_depth", default=0
)
_CHILD_TOOL_DENY_PREFIXES = ("memory", "checkpoint")


def child_allowed(tool: AgentTool, *, auto: bool) -> bool:
    """Whether a child may see ``tool`` under the parent's permission mode.

    Auto parents delegate their full active set (minus the denylist); every
    other mode delegates read tools only. The child is not a second user: it
    never exceeds what the session it was born in allows.
    """
    if tool.name in _CHILD_TOOL_DENYLIST:
        return False
    if tool.name.startswith(_CHILD_TOOL_DENY_PREFIXES):
        return False
    return auto or tool.approval == "read"


def child_tool_names(base_tools: Sequence[AgentTool], *, auto: bool = False) -> set[str]:
    """Names of the tools a child may see from ``base_tools`` under ``auto``."""
    return {tool.name for tool in base_tools if child_allowed(tool, auto=auto)}


def _live(value):
    """Resolve a static value or a live getter (model switches need the latter)."""
    return value() if callable(value) else value


#: The interactive frontend's live hook (the TUI's subagent view).
SubagentObserver = Callable[[str, str, dict], None]

#: Late binding: the observer is installed on the Runtime after bootstrap, so
#: the recorder resolves it at emit time.
ObserverSource = Callable[[], SubagentObserver | None]


def _emit(
    get_observer: ObserverSource, call_id: str, kind: str, payload: dict
) -> None:
    observer = get_observer()
    if observer is None:
        return
    try:
        observer(call_id, kind, payload)
    except Exception:  # noqa: BLE001 - a UI observer must never break a run
        return


def _progress_text(turn: int, tool: str, args: dict) -> str:
    preview = ""
    for value in args.values():
        if isinstance(value, str) and value.strip():
            preview = " " + value.strip().splitlines()[0][:60]
            break
    return f"turn {turn} · {tool}{preview}"


def _final_text(messages) -> str:
    # The last assistant message may be textless — a tool call cut off by the
    # turn/timeout budget. Fall back to the newest earlier text (often a
    # checkpoint the child wrote for exactly this case) so a truncated run
    # still returns something usable instead of "(no output)".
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


def _child_usage(messages) -> tuple[float, int]:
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


#: Tools whose ``path`` argument means "this file's content changed on disk".
#: bash-side writes are invisible here by design: shell commands are not
#: statically attributable to files (a known, documented limitation).
_WRITING_TOOLS = ("write_file", "edit_file")


def _files_touched(messages) -> list[str]:
    """Paths the child wrote, deduplicated in first-touched order.

    Extracted from the child's own tool calls — not self-reported — so the
    manifest stays honest even when the summary text embellishes.
    """
    seen: dict[str, None] = {}
    for message in messages:
        if not isinstance(message, AssistantMessage):
            continue
        for block in message.content:
            if (
                isinstance(block, ToolCall)
                and block.name in _WRITING_TOOLS
            ):
                path = (block.arguments or {}).get("path")
                if isinstance(path, str) and path:
                    seen.setdefault(path)
    return list(seen)


def _status_for(child: Agent) -> str:
    termination = child.termination
    if termination == "aborted":
        return "aborted"
    if child.error_message or termination in ("error", "no_stream"):
        return "error"
    if termination in ("max_turns", "max_cost", "loop_detected"):
        # max_turns/max_cost are historical: no child produces them any more.
        return "truncated"
    return "ok"


class _TaskRecorder:
    """Per-call side effects: persistence, card progress, live observer events."""

    #: Events a live viewer paints. Deltas ride along so a watching panel can
    #: stream the child's prose instead of waiting for each whole message; the
    #: sidecar still persists at message boundaries only.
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

    #: Minimum seconds between two progress lines pushed to the tool card.
    PROGRESS_INTERVAL = 0.1

    def __init__(
        self,
        *,
        store,
        call_id,
        name,
        model,
        messages,
        on_update,
        get_observer,
        delegation_depth: int = 0,
    ):
        self._store = store
        self._call_id = call_id
        self._name = name
        self._model = model
        self._messages = messages
        self._on_update = on_update
        self._get_observer = get_observer
        self._delegation_depth = delegation_depth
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
        )
        _emit(
            self._get_observer,
            self._call_id,
            "start",
            {"name": self._name, "model": self._model},
        )

    def on_event(self, event) -> None:
        kind = event.type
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
        if kind in self._FORWARDED:
            _emit(self._get_observer, self._call_id, "event", {"event": event})

    def snapshot(self) -> dict:
        """What the parent can see of a child that has not finished yet.

        Read by ``wait`` on every poll: cheap (one pass over the child's own
        messages) and never persisted — it exists so a supervisor can decide
        between waiting, narrowing, and killing instead of guessing.
        """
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
            "transcript": self._store.path_for(self._call_id) or "",
        }

    def finish(self, *, status, duration_ms, cost, tokens) -> None:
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
        )
        _emit(
            self._get_observer,
            self._call_id,
            "end",
            {
                "name": self._name,
                "status": status,
                "duration_ms": duration_ms,
                "cost": cost,
                "tokens": tokens,
            },
        )

    def finish_cancelled(self) -> dict:
        """Terminal record for a run stopped by cancellation, plus its stats.

        Called from ``TaskManager``'s cancellation handler, so it must stay
        synchronous and must not touch the event loop.
        """
        messages = self._messages()
        cost, tokens = _child_usage(messages)
        turns = sum(1 for message in messages if isinstance(message, AssistantMessage))
        duration_ms = int((time.monotonic() - self._started_monotonic) * 1000)
        self.finish(
            status="aborted",
            duration_ms=duration_ms,
            cost=cost,
            tokens=tokens,
        )
        return {
            "duration_ms": duration_ms,
            "cost": cost,
            "tokens": tokens,
            "turns": turns,
        }

    def _push_progress(self, event) -> None:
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


async def run_child(
    *,
    child: Agent,
    prompt_body: str,
    name: str,
    call_id: str,
    store: SubagentStore,
    started: float,
    timeout_s: int,
    on_update,
    get_observer: ObserverSource | None = None,
    run: TaskRun | None = None,
) -> tuple[str, dict]:
    """Shared dispatch body: watchdog, recorder, prompt, envelope.

    Returns ``(envelope_text, details)`` — the same tuple the TaskManager
    stores for background runs. ``run`` is that registry entry when the child
    was dispatched in the background; it is how the manager reaches this
    child's stop hook (:meth:`TaskManager.kill`) and its live progress.
    """
    # Wall-clock watchdog: the loop-level tool timeout would cancel this
    # coroutine and drop the transcript's final status, so the budget is
    # enforced child-side — abort() lets the child wind down and still
    # write its end line. A loose fuse against runaway no-output runs.
    timed_out = False
    timeout_task: asyncio.Task | None = None
    if timeout_s and timeout_s > 0:

        async def watch_timeout() -> None:
            nonlocal timed_out
            await asyncio.sleep(timeout_s)
            timed_out = True
            child.abort()

        timeout_task = asyncio.create_task(watch_timeout())

    # This spawn's depth: one below whoever dispatched it, stamped into the
    # transcript header (a runtime-only depth would reset a resumed child to
    # top-level). The value scopes to the child's body via a token reset, so
    # it never leaks to sibling dispatches in the same context.
    depth = _delegation_depth.get() + 1
    recorder = _TaskRecorder(
        store=store,
        call_id=call_id,
        name=name,
        model=getattr(child.model, "id", "") or "",
        messages=lambda: child.messages,
        on_update=on_update,
        get_observer=get_observer or (lambda: None),
        delegation_depth=depth,
    )
    recorder.start()
    child.subscribe(recorder.on_event)
    if run is not None:
        # Registered after start() so the first snapshot already has a
        # transcript path; a sync child has no run and needs none of this.
        run._stop = child.abort
        run._abort_sink = recorder.finish_cancelled
        run._snapshot = recorder.snapshot

    depth_token = _delegation_depth.set(depth)
    failure = ""
    try:
        # Usage attribution: the child's LLM calls bill as "subagent" even
        # though agent_loop would otherwise claim them as "agent".
        with usage_scope(source="subagent"):
            await child.prompt(prompt_body)
    except Exception as exc:  # noqa: BLE001 - a child crash must not kill the parent
        failure = f"{type(exc).__name__}: {exc}"
    finally:
        _delegation_depth.reset(depth_token)
        if timeout_task is not None:
            timeout_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await timeout_task

    duration_ms = round((time.monotonic() - started) * 1000)
    status = _status_for(child)
    if timed_out and status == "aborted":
        # The watchdog fired, not the user: a budget outcome, not an
        # interrupt. The envelope must say which budget and why.
        status = "truncated"
    if failure and status == "ok":
        status = "error"
    output = _final_text(child.messages)
    cost, tokens = _child_usage(child.messages)
    error = failure or child.error_message or ""
    termination = child.termination or ""
    reason = ""
    if status == "truncated":
        reason = "timeout" if timed_out else termination
    elif run is not None and run.stop_requested and status == "aborted":
        # A kill is the parent's call, not the user's ESC: name it, so the
        # envelope does not read like an interrupted run.
        reason = "killed"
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
        reason=reason,
        turns=turns,
    )
    recorder.finish(
        status=status,
        duration_ms=duration_ms,
        cost=cost,
        tokens=tokens,
    )
    details = {
        "name": name,
        "status": status,
        "duration_ms": duration_ms,
        "cost": cost,
        "tokens": tokens,
        "model": getattr(child.model, "id", "") or "",
        "termination": child.termination,
        "reason": reason,
        "turns": turns,
        "error": error,
        "files_touched": _files_touched(child.messages),
        # Cost attribution for the parent status/telemetry layer.
        "subagent_cost": cost,
        "subagent_tokens": tokens,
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
    before_tool_call: Callable | None,
    session_id: str | None = None,
) -> Agent:
    guard = ContextGuard(model.context_window)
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
                # Gateways that route on a session id (opencode-go) need it
                # on child requests too, or they refuse with a 400.
                session_id=session_id,
            )
    child.subscribe(guard.on_event)
    return child

