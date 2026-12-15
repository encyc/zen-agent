"""Stateful wrapper around :func:`~zenagent.agent.loop.agent_loop`.

The loop is a pure function: it takes a transcript, streams one run, and
appends messages to the state it was handed. Harnesses (headless CLI, REPL)
need something with a longer life than one run: they hold the transcript, want
to observe events, inject input mid-run, cancel, and know when things are idle.

``Agent`` is that shell — it mirrors what pi-agent-core's ``Agent`` class does
on top of its ``agentLoop()`` function:

* owns the transcript (``messages``) and the run configuration;
* ``subscribe`` for ``AgentEvent`` consumers, delivered serially;
* ``steer`` queues user input that the loop drains after a tool round;
* ``follow_up`` queues input that the loop drains only when the run would
  otherwise stop (a plain end of turn) — steering interrupts, follow-up
  extends;
* ``abort`` cancels the current run cooperatively (the run still ends with an
  ``aborted`` terminal state, never by raising);
* ``wait_for_idle`` resolves once the run finished *and* its ``agent_end``
  listeners settled;
* ``prompt`` / ``continue_`` / ``reset`` / ``replace_messages`` for driving it.

Only one run may be active at a time.
"""

from __future__ import annotations

import asyncio
import inspect
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from zenagent.agent import active_run
from zenagent.agent.background_result import (
    background_user_message,
    registered_sources,
    render_background_result,
)
from zenagent.agent.guard import LOOP_GUARD_THRESHOLD
from zenagent.agent.loop import AgentConfig, AgentState, agent_loop
from zenagent.agent.protocol import AgentTool
from zenagent.agent.result_budget import MAX_RESULT_BYTES
from zenagent.clock import now_ms
from zenagent.events import AbortToken, AgentEvent
from zenagent.providers.catalog import Model
from zenagent.providers.registry import StreamFn
from zenagent.types import (
    AssistantMessage,
    ImageContent,
    Message,
    TextContent,
    Usage,
    UserMessage,
)

__all__ = ["Agent"]

#: Listener signature: receives every event of a run, may be sync or async.
AgentListener = Callable[[AgentEvent], Awaitable[None] | None]


@dataclass
class _Run:
    """Bookkeeping for one in-flight run."""

    abort: AbortToken
    #: Resolved when the run (including its listeners) has settled.
    done: asyncio.Event = field(default_factory=asyncio.Event)
    error_message: str | None = None


class Agent:
    """Transcript + configuration, driven one run at a time.

    Run-visible attributes (``model``, ``thinking``, ``tools``) are read when a
    run starts, so changing them takes effect on the next turn — that is how
    the REPL's ``/model`` and ``/thinking`` commands work.
    """

    def __init__(
        self,
        model: Model | None,
        system_prompt: str,
        tools: list[AgentTool] | None = None,
        api_key: str = "",
        *,
        messages: list[Message] | None = None,
        thinking: str | None = None,
        session_id: str | None = None,
        stream_fn: StreamFn | None = None,
        before_tool_call: Callable | None = None,
        after_tool_call: Callable | None = None,
        transform_context: Callable | None = None,
        loop_guard_threshold: int = LOOP_GUARD_THRESHOLD,
        max_result_bytes: int = MAX_RESULT_BYTES,
        retries: int = 0,
        artifact_sink: Callable[[str, str], Path | None] | None = None,
        on_retry: Callable[[AssistantMessage, int, int, float], None] | None = None,
        compact_context: (
            Callable[[list[Message], Usage | None], Awaitable[list[Message] | None]]
            | None
        ) = None,
    ) -> None:
        self.model = model
        self.system_prompt = system_prompt
        self.tools: list[AgentTool] = list(tools or [])
        self.api_key = api_key
        self.thinking = thinking
        self.session_id = session_id
        self.stream_fn = stream_fn
        self.before_tool_call = before_tool_call
        self.after_tool_call = after_tool_call
        self.transform_context = transform_context
        #: ``[limits.agent]`` knobs, read when the next run starts.
        self.loop_guard_threshold = loop_guard_threshold
        self.max_result_bytes = max_result_bytes
        self.retries = retries
        #: Retry observer (``(message, attempt, max_retries, delay_s)``), wired
        #: by the app layer to the session's side-channel recorder.
        self.on_retry = on_retry
        #: Oversized tool results spill here (``(tool_name, full_text) -> path``).
        self.artifact_sink = artifact_sink
        #: Optional mid-run compaction hook invoked at turn boundaries.
        self.compact_context = compact_context

        self._state = AgentState(messages=list(messages or []))
        self._listeners: list[AgentListener] = []
        self._steering: list[str] = []
        self._follow_up: list[str] = []
        self._run: _Run | None = None
        #: Wakeups already spent by the current user turn.
        self._wake_spent = 0
        #: Consecutive auto-wake turns that spawned new background work.
        self._chained_wakes = 0
        self._pending_auto_wake = False
        self._error_message: str | None = None
        self._termination_detail: str | None = None

    # -- observability ------------------------------------------------------

    @property
    def messages(self) -> list[Message]:
        """A shallow copy of the transcript."""
        return list(self._state.messages)

    @property
    def is_streaming(self) -> bool:
        return self._run is not None

    @property
    def is_idle(self) -> bool:
        return self._run is None

    @property
    def termination(self) -> str | None:
        """Why the most recent run ended (``"stop"``, ``"loop_detected"``, ...)."""
        return self._state.termination

    @property
    def termination_detail(self) -> str | None:
        """The reason behind ``termination`` when it has one (a runaway batch)."""
        return self._termination_detail

    @property
    def error_message(self) -> str | None:
        """Error/abort detail from the most recent run, if any."""
        return self._error_message

    def subscribe(self, listener: AgentListener) -> Callable[[], None]:
        """Register an event listener; returns an unsubscribe callable."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    # -- queueing -----------------------------------------------------------

    @property
    def pending_steering(self) -> int:
        """Steering messages queued but not yet consumed by the loop."""
        return len(self._steering)

    def steer(self, text: str) -> None:
        """Queue input to be injected after the current tool round."""
        self._steering.append(text)

    def take_steering(self) -> list[str]:
        """Remove and return queued steering input (abort / clear cleanup)."""
        texts = self._steering
        self._steering = []
        return texts

    @property
    def pending_follow_up(self) -> int:
        """Follow-up messages queued but not yet consumed by the loop."""
        return len(self._follow_up)

    def follow_up(self, text: str) -> None:
        """Queue input to be injected when the run would otherwise stop.

        Unlike :meth:`steer` (which interrupts after the current tool round),
        a follow-up never interrupts: it only extends a run that reached a
        plain end of turn. Error, abort, cost and terminate stops leave the
        queue untouched for the next run.
        """
        self._follow_up.append(text)

    def drop_steering(self, index: int) -> bool:
        """Remove one queued steering entry by its delivery position.

        The controller keeps a visible row per steering message; taking that
        row back must take the queued text with it or the model still sees it.
        """
        if 0 <= index < len(self._steering):
            del self._steering[index]
            return True
        return False

    def take_follow_up(self) -> list[str]:
        """Remove and return queued follow-up input (abort / clear cleanup)."""
        texts = self._follow_up
        self._follow_up = []
        return texts

    def drop_follow_up(self, index: int) -> bool:
        """Remove one queued continuation by its delivery position.

        The controller keeps a visible row per continuation; taking that row
        back must take the queued text with it or the model still sees it.
        Mirrors :meth:`drop_steering`.
        """
        if 0 <= index < len(self._follow_up):
            del self._follow_up[index]
            return True
        return False

    # -- control ------------------------------------------------------------

    def abort(self) -> None:
        """Cooperatively cancel the current run (no-op when idle)."""
        if self._run is not None:
            self._run.abort.abort()

    async def wait_for_idle(self) -> None:
        """Wait until no run is active and its listeners have settled."""
        run = self._run
        if run is not None:
            await run.done.wait()

    async def prompt(
        self,
        text: str,
        images: list[ImageContent] | None = None,
        *,
        goal: bool = False,
    ) -> None:
        """Start a run with a new user message and return when it settles."""
        if images:
            # An image-only message (a pasted screenshot with no caption) has
            # no text: do not append an empty TextContent block for it.
            blocks: list[TextContent | ImageContent] = (
                [*images, TextContent(text=text)] if text.strip() else list(images)
            )
            await self._drive(blocks, goal=goal)
        else:
            await self._drive(text, goal=goal)

    async def continue_(self) -> None:
        """Start a run without adding a message (retry/replay), e.g. after a resume."""
        if not self._state.messages:
            raise ValueError("cannot continue: the transcript is empty")
        await self._drive(None)

    #: How many times one user turn may be restarted by finished background
    #: work. A job that starts further jobs must not keep the session alive
    #: forever; results past the budget wait for the next turn.
    MAX_AUTO_WAKES = 16
    #: Maximum consecutive auto-wake turns that each spawn new background work.
    MAX_CHAINED_WAKES = 3

    async def wake_for_background_results(self) -> bool:
        """Deliver finished background results; report whether to keep going.

        The one place a wake is decided, so the run-end path and the
        completion path cannot drift apart.
        """
        if (
            self._wake_spent >= self.MAX_AUTO_WAKES
            or self._chained_wakes >= self.MAX_CHAINED_WAKES
        ):
            return False
        if not await self.inject_background_results():
            return False
        self._wake_spent += 1
        self._pending_auto_wake = True
        return True

    def _wake_owner(self) -> str:
        """This agent's run identity, so it never collects another's output."""
        return self.session_id or f"agent-{id(self)}"

    def reset_wake_budget(self) -> None:
        """A new user turn gets a fresh budget."""
        self._wake_spent = 0
        self._chained_wakes = 0
        self._pending_auto_wake = False

    def note_auto_wake_turn(self) -> None:
        """Mark the next continuation turn as an auto-wake for chain tracking."""
        self._pending_auto_wake = True

    def _total_spawn_count(self, owner_id: str) -> int:
        return sum(source.spawn_count(owner_id) for source in registered_sources())

    async def inject_background_results(self) -> int:
        """Append finished background results to the transcript; return the count.

        A background job whose output nobody waited for still owes the model
        that output: it is the difference between a run that ended and a run
        that ended *informed*. Each result enters as a bounded, provenance
        marked message — never as something the user said — and is marked
        delivered so it is never injected a second time (an explicit ``wait``
        still answers — it re-reads the result, it does not re-inject it).

        The message is announced like any other: the transcript view and the
        session file are driven by ``message_start``/``message_end``, so
        appending silently would leave the wakeup invisible on screen and
        absent from a resumed session.

        Idle only: results that land mid-run belong to that run's own tools,
        which read them through ``wait``.
        """
        if self._run is not None:
            return 0
        owner_id = self._wake_owner()
        messages: list[UserMessage] = []
        for source in registered_sources():
            for item in source.drain_undelivered(owner_id):
                messages.append(
                    background_user_message(
                        render_background_result(
                            job_id=item.job_id,
                            status=item.status,
                            body=item.body,
                            exit_code=item.exit_code,
                            duration_ms=item.duration_ms,
                        ),
                        timestamp=now_ms(),
                    )
                )
        for message in messages:
            self._state.messages.append(message)
            await self._dispatch(
                AgentEvent(type="message_start", message=message)
            )
            await self._dispatch(AgentEvent(type="message_end", message=message))
        return len(messages)

    def replace_messages(self, messages: list[Message]) -> None:
        """Replace the whole transcript (used by ``--resume`` and ``/compact``)."""
        if self._run is not None:
            raise RuntimeError("cannot replace messages while a run is active")
        self._state.messages = list(messages)

    def project_transcript(self, view: list[Message]) -> None:
        """Swap the transcript in place for ``view`` (no run-state check).

        The runtime uses this to align the live view with a persisted rewind
        branch. Safe in the moments when the loop is suspended — it awaits
        ``transform_context`` — because the loop reads ``state.messages``
        fresh each iteration and later appends land on the swapped list.
        """
        self._state.messages[:] = view

    def reset(self) -> None:
        """Clear the transcript and pending queued input (config is kept)."""
        if self._run is not None:
            raise RuntimeError("cannot reset while a run is active")
        self._state.messages = []
        self._steering.clear()
        self._follow_up.clear()
        self._error_message = None

    # -- internals ----------------------------------------------------------

    def _config(self) -> AgentConfig:
        return AgentConfig(
            model=self.model,
            system_prompt=self.system_prompt,
            tools=list(self.tools),
            thinking=self.thinking,
            api_key=self.api_key,
            session_id=self.session_id,
            before_tool_call=self.before_tool_call,
            after_tool_call=self.after_tool_call,
            get_steering_messages=self._drain_steering,
            get_followup_messages=self._drain_follow_up,
            transform_context=self.transform_context,
            stream_fn=self.stream_fn,
            loop_guard_threshold=self.loop_guard_threshold,
            max_result_bytes=self.max_result_bytes,
            retries=self.retries,
            artifact_sink=self.artifact_sink,
            on_retry=self.on_retry,
            compact_context=self.compact_context,
        )

    async def _drain_steering(self) -> list[Message]:
        """Aggregate queued lines into one user message and clear the queue."""
        if not self._steering:
            return []
        lines = self._steering
        self._steering = []
        return [
            UserMessage(
                content="\n".join(lines),
                timestamp=now_ms(),
                steering=True,
            )
        ]

    async def _drain_follow_up(self) -> list[Message]:
        """Aggregate queued follow-up lines into one plain user message."""
        if not self._follow_up:
            return []
        lines = self._follow_up
        self._follow_up = []
        return [
            UserMessage(
                content="\n".join(lines),
                timestamp=now_ms(),
            )
        ]

    async def _dispatch(self, event: AgentEvent) -> None:
        """Deliver one event to every listener, serially, isolating failures."""
        for listener in list(self._listeners):
            try:
                result = listener(event)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # noqa: BLE001 - a bad listener must not kill the run
                print(
                    f"[zenagent] agent listener failed on {event.type}: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )

    async def _drive(
        self,
        prompt: str | list[TextContent | ImageContent] | None,
        *,
        goal: bool = False,
    ) -> None:
        if self._run is not None:
            raise RuntimeError("Agent is already running; await wait_for_idle() first")
        run = _Run(abort=AbortToken())
        self._run = run
        self._error_message = None
        self._termination_detail = None
        run_id = self._wake_owner()
        is_auto_wake = self._pending_auto_wake and prompt is None
        self._pending_auto_wake = False
        spawn_before = self._total_spawn_count(run_id) if is_auto_wake else 0
        try:
            # Tool tasks started inside the run inherit this identity, so
            # per-run tool state (read-before-write) cannot leak between
            # sessions that share one process.
            with active_run.bind(run_id):
                async for event in agent_loop(
                    prompt, self._state, self._config(), run.abort, user_goal=goal
                ):
                    await self._dispatch(event)
                    if event.type == "agent_end":
                        run.error_message = _terminal_error(self._state.messages)
                        self._termination_detail = event.detail
        except BaseException:
            # Task cancellation propagates, but the run must still become idle.
            self._error_message = run.error_message or "run cancelled"
            raise
        finally:
            if is_auto_wake and self._total_spawn_count(run_id) > spawn_before:
                self._chained_wakes += 1
            self._error_message = run.error_message
            self._run = None
            run.done.set()


def _terminal_error(messages: list[Message]) -> str | None:
    """Error/abort text from the run's last assistant message, if it failed."""
    for message in reversed(messages):
        if isinstance(message, AssistantMessage):
            if message.stop_reason in ("error", "aborted"):
                return message.error_message or message.stop_reason
            return None
    return None
