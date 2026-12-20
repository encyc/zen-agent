"""ChatController: one run at a time, view-model state, pending queue."""

from __future__ import annotations

import asyncio
import time
import weakref
from collections.abc import Callable
from pathlib import Path

from zenagent.agent.background_result import subscribe_all_finish_hooks
from zenagent.agent.session import Session
from zenagent.app import compaction_chat
from zenagent.app.attachments_state import Attachments
from zenagent.app.commands.compact import should_auto_compact
from zenagent.app.context import build_context_report
from zenagent.app.error_notice import bug_notice, run_error_notice
from zenagent.app.git import git_status
from zenagent.app.goal import chat as goal_chat
from zenagent.app.pending import PendingItem, PendingQueue, sync_mirror_lanes
from zenagent.app.retry import prepare_retry
from zenagent.app.runtime.core import Runtime
from zenagent.app.subagent_tracker import SubagentTracker
from zenagent.app.support import (
    cache_hit_ratio,
    context_occupancy,
    guard_usage_api,
    model_api_of,
    model_id_of,
    model_window_of,
)
from zenagent.app.swarm_wiring import AppSwarmBridge
from zenagent.app.views import (
    JobLogView,
    JobView,
    MessageView,
    PendingLane,
    PendingMessage,
    RunStatus,
    SubagentView,
    ToolCallView,
    TranscriptBuilder,
    TranscriptNotice,
    TranscriptView,
    job_views,
    last_request_usage,
    sort_jobs,
    usage_total,
)
from zenagent.events import AbortToken, AgentEvent
from zenagent.i18n import t
from zenagent.subagent.registry import get_subagent_manager
from zenagent.subagent.store import carry_subagent_dir
from zenagent.tools.jobs import get_job_manager
from zenagent.tools.todo import coerce_todo_phases, load_todo_phases
from zenagent.types import ImageContent, Usage

#: How long one prompt waits for MCP servers that were still connecting when
#: the app booted. Long enough for a normal server to land, short enough that
#: a wedged one delays a prompt instead of appearing to hang it.
MCP_PROMPT_GRACE_S = 2.0

__all__ = ["ChatController"]


def _inflight_subagent_ids() -> set[str]:
    """Call ids of background children still running (they pin their store)."""
    return get_subagent_manager().running_call_ids()


def _maybe_append_compaction_notice(
    notices: list[TranscriptNotice], event: AgentEvent, notify
) -> None:
    if event.type != "context_compacted" or event.compaction is None:
        return
    info = event.compaction
    notices.append(
        TranscriptNotice(
            kind="info",
            text=(
                f"context compacted mid-run "
                f"({info.before_messages} → {info.after_messages} messages)"
            ),
        )
    )
    notify()


class ChatController:
    """Drives the agent and exposes snapshots a frontend can render."""

    def __init__(
        self, runtime: Runtime, *, on_change: Callable[[], None] = lambda: None
    ) -> None:
        self.runtime = runtime
        runtime.error_notice_listeners.append(self.set_last_error)
        runtime.goal_resume = self.maybe_continue_goal
        self.on_change = on_change
        self._builder = TranscriptBuilder()
        #: Subagent transcripts, sidebar rows and spend (see SubagentTracker).
        self._subagents = SubagentTracker(self._notify)
        #: On-demand Coding Swarm bridge (inactive until `/swarm` or restore).
        self.swarm = AppSwarmBridge(runtime, chat=self)
        runtime.swarm = self.swarm  # type: ignore[attr-defined]
        self.swarm.restore_if_present()
        #: Pending user input, in creation order: ``queue`` entries wait for the
        #: run to end, ``steer`` entries are injected at the next step boundary.
        self._pending_queue = PendingQueue()
        self._task: asyncio.Task | None = None
        self._running = False
        #: Serializes interrupt takeovers: abort → wait → submit must not
        #: interleave with another takeover, or two runs would start at once.
        self._interrupt_lock = asyncio.Lock()
        #: True while a compaction runs (automatic or manual): the controller
        #: stays busy so a submit queues instead of racing the summarizer (C2).
        self._compacting = False
        #: The live compaction's cancellation token, so Esc can stop a
        #: summarizer that would otherwise hold the request for tens of
        #: seconds. ``None`` when no compaction is in flight.
        self._compact_abort: AbortToken | None = None
        #: Last finished turn: wall time and output tokens (status segments).
        self._turn_ms = 0
        self._turn_output = 0
        _subscribe_wake_hooks(self)
        #: Provider failure from the last run, shown by the TUI's error banner.
        self._last_error = ""
        #: Out-of-band lines (compaction dividers, auto-compaction failures) the
        #: frontend drains on refresh.
        self._notices: list[TranscriptNotice] = []
        #: Images attached with /image that will ride along with the next prompt.
        self._attachments = Attachments()
        #: Latest canonical todo phases (``details["phases"]`` shape) for the
        #: HUD. Seeded from the current session's sidecar so resume/start shows
        #: the list before the first tool call of the restored transcript.
        self._todos: list[dict] = load_todo_phases(self._session_path())
        #: Goal loop bookkeeping. ``_goal_turn`` marks the run that just
        #: finished; ``_turn_tool_calls`` feeds the no-progress detector.
        self._goal_turn = False
        self._goal_run_id: str | None = None
        self._turn_tool_calls = 0
        self._goal_checking = False
        self._frontend_ready = False
        self._goal_usage_at_start = Usage()
        self._goal_subagent_tokens_at_start = 0
        self._goal_started_at: float | None = None
        runtime.agent.subscribe(self._on_event)

    # -- snapshots ----------------------------------------------------------

    @property
    def transcript(self) -> list[TranscriptView]:
        return list(self._builder.views)

    def reload_todos(self) -> None:
        """Re-read the session todo sidecar (after the /todo editor wrote it)."""
        self._todos = load_todo_phases(self._session_path())
        self._notify()

    def last_assistant_text(self) -> str:
        """The most recent assistant prose, or ``''`` when there is none.

        Plan review reads this: plan mode is still "read-only + a prompt note",
        so the plan itself is just the model's last answer.
        """
        for view in reversed(self.transcript):
            if (
                isinstance(view, MessageView)
                and view.kind == "assistant"
                and view.text.strip()
            ):
                return view.text.strip()
        return ""

    @property
    def todos(self) -> list[dict]:
        """Current todo phases for the HUD (``[]`` while there is no list)."""
        return list(self._todos)

    def _session_path(self) -> Path | None:
        session = getattr(self.runtime, "session", None)
        return Path(session.path) if session is not None else None

    @property
    def busy(self) -> bool:
        """True while a run or an automatic compaction owns the agent.

        ``submit`` sets the task synchronously, so a frontend can tell "busy"
        apart from "the run has not started its first await yet".
        """
        return self._task is not None or self._compacting

    @property
    def status(self) -> RunStatus:
        agent = self.runtime.agent
        usage = usage_total(agent.messages)
        # Occupancy is the last request, not the session total: the newest
        # assistant turn is already inside the prompt the next request sends.
        last = last_request_usage(agent.messages)
        context_used = (
            context_occupancy(last, guard_usage_api(self.runtime.guard, agent.model))
            if last is not None
            else 0
        )
        subagents = self._subagent_views()
        git = git_status(self.runtime.cwd)
        goal_ctl = getattr(self.runtime, "goal", None)
        goal_view = goal_ctl.snapshot() if goal_ctl is not None else None
        return RunStatus(
            model_id=model_id_of(agent.model),
            thinking=agent.thinking,
            running=self._running or self._compacting,
            compacting=self._compacting,
            input_tokens=usage.input,
            output_tokens=usage.output,
            cache_read=usage.cache_read,
            cache_write=usage.cache_write,
            cache_hit_ratio=cache_hit_ratio(usage, model_api_of(agent.model)),
            turn_ms=self._turn_ms,
            turn_output_tokens=self._turn_output,
            last_error=self._last_error,
            cost=usage.cost.total,
            context_used=context_used,
            context_window=model_window_of(agent.model),
            follow_ups=self._pending_queue.count("queue"),
            # Derived from the queue, not the engine: the number labels the
            # row the user can see, and a mirror can outlive its engine copy
            # for one notification. Counting the engine would let the card say
            # "0" above a row that is still right there.
            steering=self._pending_queue.count("steer"),
            continuing=self._pending_queue.count("continue"),
            pending=self._pending_queue.items,
            session_name=Path(self.runtime.session.path).stem,
            cwd=str(self.runtime.cwd),
            mode=self.runtime.mode,
            git_branch=git.branch if git else "",
            git_staged=git.staged if git else 0,
            git_dirty=git.dirty if git else 0,
            git_untracked=git.untracked if git else 0,
            todos=self.todos,
            subagent_cost=self._subagents.cost,
            subagent_tokens=self._subagents.tokens,
            jobs=self._job_views(),
            subagents=subagents,
            active_subagent=next(
                (view.call_id for view in subagents if view.status == "running"), None
            ),
            context=build_context_report(
                getattr(self.runtime, "prompt_report", None),
                agent.tools,
                agent.messages,
                self.runtime.guard.last_usage,
                context_used,
                model_window_of(agent.model),
            ),
            goal=goal_view,
        )

    # -- work-in-progress snapshots -----------------------------------------

    def _job_views(self) -> list[JobView]:
        """Background jobs started inside this runtime's workspace."""
        try:
            manager = get_job_manager()
        except RuntimeError:  # no running loop (headless, sync tests)
            return []
        workspace = Path(self.runtime.root).resolve()
        visible = [
            job
            for job in manager.list()
            if not getattr(job, "cwd", "")
            or Path(job.cwd).resolve().is_relative_to(workspace)
        ]
        return sort_jobs(job_views(visible))

    def _subagent_views(self) -> list[SubagentView]:
        return self._subagents.views(
            list(self._builder.cards.values()), session_path=self._session_path()
        )

    def job_log(self, job_id: str) -> JobLogView | None:
        """One background job's bounded output; None when it is already retired."""
        try:
            job = get_job_manager().snapshot(job_id)
        except RuntimeError:  # no running loop
            return None
        if job is None:
            return None
        return JobLogView(
            id=str(job.id),
            command=str(job.command),
            status=str(job.status),
            duration_ms=job.duration_ms,
            exit_code=job.exit_code,
            output=job.output,
            truncated=bool(job.truncated),
        )

    # -- subagent transcripts -----------------------------------------------

    def on_subagent_event(self, call_id: str, kind: str, payload: dict) -> dict | None:
        """Live hook from ``subagent.tools``: the row patch a watcher should push."""
        return self._subagents.on_event(call_id, kind, payload)

    def subagent_transcript(
        self, call_id: str
    ) -> list[MessageView | ToolCallView] | None:
        """Live buffer first, persisted sidecar otherwise (after resume)."""
        return self._subagents.transcript(call_id, session_path=self._session_path())

    # -- commands -----------------------------------------------------------

    async def submit(
        self, text: str, *, images: list[ImageContent] | None = None
    ) -> None:
        """Start a run, or queue the text when one is already running.

        ``images`` overrides the pending attachment list; otherwise whatever was
        attached with ``/image`` rides along and is cleared once the run starts.
        """
        self.swarm.interrupt_coordinator_wait()
        pending = self._attachments.take(images)
        if self._running or self._compacting:
            self.queue_follow_up(text, pending)
            return
        # Mark busy before the task is scheduled: a takeover arriving in the
        # gap would otherwise see "idle" and start a second run on the agent.
        self._running = True
        # A new user turn gets a fresh wakeup budget.
        self.runtime.agent.reset_wake_budget()
        self._task = asyncio.create_task(self._run(text, pending))

    def submit_swarm_event(self, text: str) -> bool:
        """Start a Coordinator turn for a trusted ``<swarm-board-event>`` when idle."""
        if self._running or self._compacting or self._task is not None:
            return False
        self._running = True
        self._task = asyncio.create_task(self._run(text))
        return True

    # -- goal loop -----------------------------------------------------------

    def start_goal(
        self,
        objective: str,
        *,
        check: str | None = None,
    ) -> str:
        """Set a goal and start its first turn (or defer while busy)."""

        return goal_chat.start_goal(
            self, objective, check=check
        )

    def maybe_continue_goal(self) -> None:
        """Start a goal turn when the controller is idle and the goal is active."""

        goal_chat.maybe_continue_goal(self)

    def on_frontend_ready(self) -> None:
        """Resume an active goal once, after the first frontend paint."""

        goal_chat.on_frontend_ready(self)

    @property
    def attachments(self) -> list[ImageContent]:
        """Pending images attached but not yet sent."""
        return self._attachments.all()

    def attach_image(self, block: ImageContent) -> None:
        self._attachments.add(block)
        self._notify()

    def remove_attachment(self, index: int) -> None:
        if self._attachments.remove(index):
            self._notify()

    def clear_attachments(self) -> None:
        if self._attachments.clear():
            self._notify()

    def queue_follow_up(
        self, text: str, images: list[ImageContent] | None = None
    ) -> None:
        """Queue a follow-up; ``images=None`` takes the pending attachments."""
        if not text.strip():
            return
        blocks = self._attachments.take(images)
        self._pending_queue.queue(text, blocks)
        self._notify()

    def follow_up(self, text: str) -> bool:
        """Queue text that extends the live run when it would otherwise stop.

        Three lanes, three intents: :meth:`queue_follow_up` saves the message
        for the *next* run, :meth:`steer` interrupts the current one after its
        tool round, and a follow-up rides the kernel channel — the run keeps
        going with the text as a normal user turn. Text-only: attachments need
        the queue lane.
        """
        cleaned = text.strip()
        if not cleaned:
            return False
        if not self.runtime.agent.is_streaming:
            # Nothing to extend: park it for the next run rather than leave it
            # on the agent until some later turn happens to stop.
            self.queue_follow_up(cleaned)
            return True
        self._add_pending(cleaned, [], "continue")
        self.runtime.agent.follow_up(cleaned)
        self._notify()
        return True

    def clear_continuations(self) -> int:
        """Drop the queued continuations without touching the other lanes."""
        cleared = clear_lane(self.runtime.agent, self._pending_queue, "continue")
        if cleared:
            self._notify()
        return cleared

    def clear_pending(self) -> int:
        """Drop every pending message (queue, steering and follow-ups).

        Undelivered steering and follow-ups also live on the agent; reclaim
        them too, or they would be injected into the next request after the
        user cleared.
        """
        cleared = clear_everything(self.runtime.agent, self._pending_queue)
        if cleared:
            self._notify()
        return cleared

    def drop_pending(self) -> int:
        """Discard pending messages, leaving one notice when anything went.

        Used when the conversation itself changes (session switch, undo, fork,
        retry): queued text written for the old transcript must not be sent into
        the new one.
        """
        cleared = self.clear_pending()
        if cleared:
            self._notices.append(
                TranscriptNotice("info", t("notice.pending_dropped", n=cleared))
            )
            self._notify()
        return cleared

    def clear_follow_ups(self) -> None:
        """Backwards-compatible alias for :meth:`clear_pending`."""
        self.clear_pending()

    def _take_pending_row(self, pending_id: int) -> PendingItem | None:
        """Pop one visible row and the engine copy that mirrors it.

        The injected lanes also live on the agent: dropping the visible row
        without dropping the queued text would deliver it anyway. The queue
        lane has no engine copy, so nothing to drop there.
        """
        item = self._pending_queue.find(pending_id)
        if item is None:
            return None
        lane = item.message.lane
        ordinal = (
            None if lane == "queue" else self._pending_queue.lane_ordinal(pending_id, lane)
        )
        taken = self._pending_queue.take(pending_id)
        if taken is not None and ordinal is not None:
            drop_from_engine(self.runtime.agent, lane, ordinal)
        return taken

    def dequeue_pending(self, pending_id: int, *, keep_text: bool = True) -> str | None:
        """Take one pending row out of the card, from either lane.

        ``keep_text`` returns the text so the composer can show it again (the
        card's 取回). ``keep_text=False`` is the card's 丢弃: the row goes away
        and the text is not put back. Attachment images come back either way —
        a discard must not silently destroy an image the user attached.
        """
        taken = self._take_pending_row(pending_id)
        if taken is None:
            return None
        if taken.images:
            self._attachments.prepend(taken.images)
        self._notify()
        if not keep_text:
            return None
        return taken.message.text

    def dequeue_follow_up(self) -> str | None:
        """Take the most recently queued follow-up back out of the queue.

        omp's dequeue semantics: the last thing you queued is the one you most
        likely want to edit, so pop from the end. Returns ``None`` when empty.
        """
        taken = self._pending_queue.dequeue_latest()
        if taken is None:
            return None
        text, images = taken
        if images:
            self._attachments.prepend(images)  # back into the composer
        self._notify()
        return text

    def _add_pending(
        self,
        text: str,
        images: list[ImageContent] | None,
        lane: PendingLane,
    ) -> PendingMessage:
        """Append one pending entry and return its view-model snapshot."""
        return self._pending_queue.add(text, images, lane)

    async def deliver(self, text: str) -> None:
        """Deliver an externally-originated message (a zen worker report).

        Streaming: steer into the running turn's next step boundary. Idle:
        wake the conversation with a run of its own — a report must not sit in
        the follow-up queue waiting for the person to type. ``submit``'s own
        busy fallback (compaction, a run that just finished) queues the text.
        """
        if not text.strip():
            return
        if self.runtime.agent.is_streaming:
            self.steer(text)
            return
        await self.submit(text)

    def steer(self, text: str) -> None:
        """Deliver ``text`` at the running turn's next step boundary.

        Falls back to the follow-up queue when no run is streaming (compaction,
        or a run that just finished), so nothing is silently stranded.
        """
        if not text.strip():
            return
        self.swarm.interrupt_coordinator_wait()
        if not self.runtime.agent.is_streaming:
            self.queue_follow_up(text)
            return
        self._add_pending(text, [], "steer")
        self.runtime.agent.steer(text)
        self._notify()

    def promote(self, pending_id: int, to: PendingLane = "steer") -> str:
        """Re-time one queued entry into an injected lane (``steer`` default).

        Returns ``"ok"``, ``"blocked_images"`` (both injected channels are
        text-only), ``"not_running"`` (no live run to inject into), or
        ``"missing"`` (unknown id, or not in the queue lane).
        """
        item, refusal = promotable(
            self._pending_queue, self.runtime.agent, pending_id, to
        )
        if item is None:
            return refusal
        # Leaving a lane means leaving its engine copy too, or the model gets
        # the text from both channels.
        leaving = item.message.lane
        if leaving != "queue":
            ordinal = self._pending_queue.lane_ordinal(pending_id, leaving)
            if ordinal is not None:
                drop_from_engine(self.runtime.agent, leaving, ordinal)
        self._pending_queue.remove(item)
        self._add_pending(item.message.text, [], to)
        retimed(self.runtime.agent, item.message.text, to)
        self._notify()
        return "ok"

    async def interrupt_with(self, text: str) -> None:
        """Send ``text`` now: abort the live turn, then start a fresh run.

        Steering waits for the next tool round (or the turn's end); this is
        the "send it now" lane the docks offer next to 取回. The interrupted
        turn keeps its transcript; the text becomes an ordinary user turn.
        """
        cleaned = text.strip()
        if not cleaned:
            return
        async with self._interrupt_lock:
            if not (self._running or self._compacting):
                await self.submit(cleaned)
                return
            self.abort()
            await self.wait_for_idle()
            await self.submit(cleaned)
            # Give the scheduled run one step to bind: Agent.abort() is a no-op
            # while no run exists, so a takeover landing in this gap would
            # silently lose its cancellation and the texts would run in FIFO.
            await asyncio.sleep(0)

    async def interrupt_pending(self, pending_id: int) -> bool:
        """Deliver one pending row immediately; ``False`` when it is gone."""
        taken = self.dequeue_pending(pending_id)
        if taken is None:
            return False
        await self.interrupt_with(taken)
        return True

    def abort(self) -> None:
        # A compaction is not an agent run: aborting the agent would leave the
        # summarizer streaming and the session blocked for its whole duration.
        self.cancel_compaction()
        self.swarm.interrupt_coordinator_wait()
        self.runtime.agent.abort()
        self._notify()

    def set_last_error(self, message: str) -> None:
        """Show a frontend-initiated problem in the dock banner.

        Used for setup states that block a run before the agent starts (a first
        launch without an API key); a provider failure still overwrites it on
        the next run.
        """
        message = (message or "").strip()
        if message == self._last_error:
            return
        self._last_error = message
        self._notify()

    def clear_last_error(self) -> None:
        """Dismiss the provider-error banner (click on the dock row)."""
        if self._last_error:
            self._last_error = ""
            self._notify()

    def take_notices(self) -> list[TranscriptNotice]:
        """Drain out-of-band lines the frontend should render (dividers, info)."""
        notices = self._notices
        self._notices = []
        return notices

    @property
    def notices_snapshot(self) -> list[TranscriptNotice]:
        """Read-only copy of the pending notices; draining is the caller's call."""
        return list(self._notices)

    def _before_tokens(self) -> int:
        last = last_request_usage(self.runtime.agent.messages)
        if last is not None:
            api = guard_usage_api(
                self.runtime.guard, self.runtime.agent.model
            )
            return context_occupancy(last, api)
        usage = usage_total(self.runtime.agent.messages)
        return usage.input + usage.output

    async def compact_now(self, *, force: bool = False) -> str | None:
        """Summarize the transcript in place behind a compaction boundary.

        The body lives in ``zenagent/app/compaction_chat.py`` (this file is on
        the architecture allowlist and may only shrink); it needs the same
        controller state, so it takes ``self`` as its subject.
        """
        return await compaction_chat.compact_now(self, force=force)

    @property
    def compacting(self) -> bool:
        """True while a compaction (manual or automatic) is in flight."""
        return self._compacting

    def cancel_compaction(self) -> bool:
        """Abort an in-flight compaction; False when none is running."""
        token = self._compact_abort
        if token is None:
            return False
        token.abort()
        return True

    def reload_transcript(self, *, drop_pending: bool = False) -> None:
        """Rebuild views from the whole session file (after a switch or compact).

        Once a session was compacted in place (``segment_start`` set), the
        display reads the full transcript — pre-boundary history stays visible
        as scrollback — and the builder draws one divider at ``segment_start``,
        where the model's live context was cut. Sessions without a cut keep
        building from the live agent messages: the file and the transcript are
        the same rows then, and in-memory-only state (a run that has not been
        persisted yet) must not blink out of the view.

        ``drop_pending`` also discards anything queued for the old conversation:
        callers that replace or rewind the transcript pass it, compaction does
        not (queued turns still belong to the same session).
        """
        if drop_pending:
            self.drop_pending()
        session = getattr(self.runtime, "session", None)
        if session is not None:
            session.ensure_loaded()
        records = list(getattr(session, "records", []) or [])
        divider_at = getattr(session, "segment_start", None)
        if divider_at is None:
            self._builder.load(self.runtime.agent.messages, records)
        else:
            assert session is not None  # a segment start only exists with a session
            display = Session(session.path).load()
            self._builder.load(display, records, divider_at=divider_at)
        # Switching sessions/compaction changes the sidecar the HUD reads and
        # starts a fresh subagent-cost accounting bucket.
        self._subagents.reset()
        self._todos = load_todo_phases(self._session_path())
        self._notify()

    def clear(self) -> None:
        self.drop_pending()
        self.runtime.agent.reset()
        self._builder.reset()
        self._subagents.reset()
        self._attachments.clear()  # always drops, notify fires below
        todo_tool = getattr(self.runtime, "todo_tool", None)
        if todo_tool is not None:
            todo_tool.clear()
        self._todos = []
        self._notify()

    def clear_todos(self) -> int:
        """Drop the todo list (tool state and sidecar) without touching the run.

        Agents sometimes finish a turn without emptying their list, which
        leaves stale rows in the HUD; the user gets a direct clear. Returns how
        many tasks were dropped.
        """
        dropped = sum(len(phase.get("tasks") or []) for phase in self._todos)
        todo_tool = getattr(self.runtime, "todo_tool", None)
        if todo_tool is not None:
            todo_tool.clear()
        self._todos = []
        self._notify()
        return dropped

    def retry(self) -> str | None:
        """Drop everything after the last user message and run that turn again.

        The user message is dropped too and re-sent, so the transcript never
        ends up with two copies of the same prompt. Shares the truncation logic
        with the REPL through :func:`zenagent.app.retry.prepare_retry`.
        """
        if self._running:
            return None
        self.drop_pending()
        old_path = self.runtime.session.path
        prepared = prepare_retry(
            self.runtime.agent, self.runtime.session, root=self.runtime.root
        )
        if prepared is None:
            return None
        text, new_session = prepared
        carry_subagent_dir(old_path, new_session.path, skip=_inflight_subagent_ids())
        self.runtime.session = new_session
        todo_tool = getattr(self.runtime, "todo_tool", None)
        if todo_tool is not None:
            todo_tool.bind_session(new_session.path)
        self._todos = load_todo_phases(self._session_path())
        new_session.ensure_loaded()
        self._builder.load(self.runtime.agent.messages, list(new_session.records))
        self._subagents.clear_transcripts()
        self._task = asyncio.create_task(self._run(text))
        self._notify()
        return text

    async def wait_for_idle(self) -> None:
        while self._task is not None:
            task = self._task
            await asyncio.gather(task, return_exceptions=True)

    # -- run loop -----------------------------------------------------------

    async def _run(
        self,
        text: str | None,
        images: list[ImageContent] | None = None,
        *,
        goal: bool = False,
    ) -> None:
        self._running = True
        self._last_error = ""
        goal_chat.begin_goal_turn(self, goal)
        self._notify()
        # Tools still connecting at boot land before the model sees them: a
        # run that started on the partial list would silently lack them for
        # its whole turn. Bounded, so a dead server costs this run a short
        # wait and never the boot.
        await self.runtime.wait_mcp(MCP_PROMPT_GRACE_S)
        started = time.monotonic()
        before_output = usage_total(self.runtime.agent.messages).output
        failure = ""
        try:
            if text is None:
                try:
                    await self.runtime.agent.continue_()
                except ValueError:
                    # Nothing to continue: keep the steering text visible
                    # instead of raising out of the task.
                    self._demote_steering()
            elif goal:
                await self.runtime.agent.prompt(
                    text, images=images or None, goal=True
                )
            else:
                await self.runtime.agent.prompt(text, images=images or None)
        except Exception as exc:  # noqa: BLE001 - surfacing ANY escaped bug is the contract
            # Provider failures end with termination="error" inside the loop;
            # an exception escaping the loop is zenagent's own bug, and without
            # this catch it would kill the run silently (the task's exception
            # is never retrieved). Surface it as an actionable notice and treat
            # the run as errored, so steering demotes and the queue never
            # auto-drains on top of a crash.
            failure = bug_notice(repr(exc))
        finally:
            termination = "error" if failure else self.runtime.agent.termination
            # Aborts and provider errors skip message_end; do not leave a row
            # ticking after the run is over.
            self._builder.finalize()
            self._turn_ms = int((time.monotonic() - started) * 1000)
            self._turn_output = (
                usage_total(self.runtime.agent.messages).output - before_output
            )
            if termination == "error":
                # The headline tells the user what to do (top up, check the
                # key, file an issue); the raw provider text rides along as
                # evidence (app/error_notice.py).
                self._last_error = failure or run_error_notice(
                    self.runtime.agent.error_message
                )
            if termination == "loop_detected":
                # A guard kill is not a token the reader should have to decode:
                # the transcript line names the batch the model kept repeating.
                detail = self.runtime.agent.termination_detail
                text = t("notice.loop_detected")
                self._notices.append(
                    TranscriptNotice("info", f"{text} ({detail})" if detail else text)
                )
            self._notify()
            # A steer typed after the last step boundary never reached the
            # model. A normal finish continues the run so the model answers it
            # at the next request; any other ending demotes it to a visible
            # follow-up (never silently stranded, never auto-retried).
            # A background result and undelivered steer both keep the turn
            # alive; a non-stop ending demotes the steer instead of retrying.
            continuation = await _settle_continuation(self, termination)
            # Stay busy (running=True, task set) through the summarizer call so
            # a submit during compaction queues instead of racing it. Queued
            # turns go first: compress only between bursts (Review Focus #1).
            if termination != "aborted" and not self._pending_queue.items:
                await self._maybe_auto_compact()
            goal_ctx = goal_chat.settle_goal_turn(self, termination)
            goal_started = False
            if not continuation and not self._pending_queue.items:
                goal_started = await goal_chat.end_goal_turn(self, ctx=goal_ctx)
            if not goal_started:
                self._running = False
                self._task = None
                self._notify()
                if continuation:
                    self._task = asyncio.create_task(self._run(None))
                elif termination == "stop":
                    # Only a normal finish auto-drains the queue. An error/cap
                    # ending leaves the pending rows visible and the banner up;
                    # the user decides when to run again (Review Focus #4).
                    item = self._pending_queue.take_next_queue_item()
                    if item is not None:
                        self._task = asyncio.create_task(
                            self._run(item.message.text, item.images)
                        )
            if (
                not continuation
                and not goal_started
                and not self._pending_queue.items
            ):
                # A goal set while the previous run was busy starts here; the
                # goal loop never owns the controller while a user task is set.
                goal_chat.maybe_continue_goal(self)
                if self._task is None and termination == "stop":
                    self.swarm.drain_coordinator_wake(after_turn=True)

    def _demote_steering(self) -> None:
        """Turn undelivered steering into visible queue entries (nothing lost)."""
        demote_lane(self, "steer", self.runtime.agent.take_steering())

    def _demote_continuations(self) -> None:
        """Turn undelivered continuations into visible queue entries.

        Same rule as :meth:`_demote_steering`: a run that ended in anything but
        a clean stop leaves the text where the user can see it and decide,
        never auto-retried into the next run.
        """
        demote_lane(self, "continue", self.runtime.agent.take_follow_up())

    async def _maybe_auto_compact(self) -> None:
        """One automatic compaction; failures become a transcript notice."""
        if not getattr(self.runtime, "auto_compact", True):
            return
        if not should_auto_compact(
            self.runtime.guard.last_usage,
            model_window_of(self.runtime.agent.model),
            threshold=self.runtime.limits.compact_threshold,
            api=guard_usage_api(
                self.runtime.guard, self.runtime.agent.model
            ),
            messages=self.runtime.agent.messages,
        ):
            return
        self._compacting = True
        self._notify()
        try:
            await self.compact_now(force=True)
        except Exception as exc:  # noqa: BLE001 - never break the session
            self._notices.append(
                TranscriptNotice(
                    "info", t("notice.auto_compaction_failed", error=exc)
                )
            )
        finally:
            self._compacting = False
            self._notify()

    # -- event → view models ------------------------------------------------

    def _on_event(self, event: AgentEvent) -> None:
        _maybe_append_compaction_notice(self._notices, event, self._notify)
        if event.type == "tool_execution_end":
            self._turn_tool_calls += 1
        elif event.type == "message_end":
            # Usage is charged after the turn (settle_goal_turn); nothing here
            # needs to watch a budget any more.
            pass
        changed = self._builder.apply(event)
        if (
            event.type in ("tool_execution_start", "tool_execution_end")
            and event.tool_name == "subagent"
        ):
            self._subagents.invalidate_disk()
        if event.type == "tool_execution_end":
            # The ``tool_end`` record is the runtime's (so headless sessions
            # carry it too); here we only fold the same event into view state.
            details = dict(getattr(event.result, "details", None) or {})
            if (
                event.tool_name in ("subagent", "subagent_control")
                and "subagent_cost" in details
            ):
                self._subagents.add_spend(
                    float(details.get("subagent_cost") or 0.0),
                    int(details.get("subagent_tokens") or 0),
                )
            if event.tool_name == "todo" and "phases" in details:
                # The tool returns the canonical snapshot even for a rejected
                # call, so the HUD always reflects the stored list.
                self._todos = coerce_todo_phases(details.get("phases"))
        if sync_mirror_lanes(
            self._pending_queue,
            {
                "steer": self.runtime.agent.pending_steering,
                "continue": self.runtime.agent.pending_follow_up,
            },
        ):
            changed = True
        if changed:
            self._notify()

    def _notify(self) -> None:
        self.on_change()


def _subscribe_wake_hooks(controller: ChatController) -> None:
    """Wake an idle session when its background work finishes.

    A run-end check only sees jobs that finished before the turn did. The
    interesting case is the opposite one — a suite that takes three minutes
    after the model stopped talking — so completion reaches the controller
    itself. Held weakly: a dropped controller is never woken by a job it no
    longer owns, and the hook outlives it harmlessly.
    """
    import zenagent.subagent.registry
    import zenagent.tools.jobs  # noqa: F401 - register jobs source

    reference = weakref.ref(controller)

    def on_finished(_finished) -> None:
        live = reference()
        if live is not None:
            _on_background_finished(live)

    subscribe_all_finish_hooks(on_finished)


def _on_background_finished(controller: ChatController) -> None:
    """Start a run for a result nobody is collecting, unless one is live."""
    if controller._running or controller._compacting or controller._task is not None:
        return  # the live run (or its teardown check) owns this result
    agent = controller.runtime.agent
    if agent.is_streaming:
        return
    # Only a clean ending wakes. An error or an abort leaves the result for
    # the user: silently re-firing a failed request per landing job would turn
    # one 401 into a loop the user never asked for.
    if agent.termination not in (None, "stop"):
        return
    controller._running = True
    controller._notify()
    controller._task = asyncio.create_task(_wake_run(controller))


async def _wake_run(controller: ChatController) -> None:
    """Deliver the finished result, then take the turn it enables."""
    try:
        woke = await controller.runtime.agent.wake_for_background_results()
    except Exception as exc:  # noqa: BLE001 - never wedge the controller busy
        controller._running = False
        controller._task = None
        controller._notify()
        controller.set_last_error(bug_notice(repr(exc)))
        return
    if not woke:
        controller._running = False
        controller._task = None
        controller._notify()
        return
    await controller._run(None)


def promotable(queue, agent, pending_id: int, to: PendingLane = "steer"):
    """The row ``pending_id`` if it may be re-timed to ``to``, else the refusal.

    A row may move between the injected lanes in either direction (queue ->
    steer, queue -> continue, continue -> steer); what it may not do is move
    into the lane it already sits in, and an image-bearing row may not enter a
    text-only lane at all.
    """
    item = queue.find(pending_id)
    if item is None:
        return None, "missing"
    if item.message.lane == to or to == "queue":
        return None, "missing"
    if item.images:
        return None, "blocked_images"
    if not agent.is_streaming:
        return None, "not_running"
    return item, "ok"


def clear_everything(agent, queue: PendingQueue) -> int:
    """Empty every lane on both sides; returns the rows that left the card.

    The engine copies carry the same texts the rows mirror, so they are taken
    down (nothing may be injected after a clear) but never counted: the number
    the user reads is the number of rows that disappeared.
    """
    cleared = queue.clear()
    agent.take_steering()
    agent.take_follow_up()
    return cleared


def clear_lane(agent, queue: PendingQueue, lane: PendingLane) -> int:
    """Empty one injected lane on both sides (engine copy and mirror rows).

    Returns the engine's count, which is what the caller reports: the mirror
    is a view of that queue, not a second queue.
    """
    taken = len(agent.take_follow_up() if lane == "continue" else agent.take_steering())
    rows = queue.count(lane)
    queue.remove_lane(lane)
    return max(taken, rows)


def drop_from_engine(agent, lane: PendingLane, ordinal: int) -> None:
    """Remove the engine copy at ``ordinal`` so a taken-back row is not sent."""
    if lane == "steer":
        agent.drop_steering(ordinal)
    else:
        agent.drop_follow_up(ordinal)


def retimed(agent, text: str, lane: PendingLane) -> None:
    """Hand ``text`` to the engine channel that matches the row's new lane."""
    if lane == "continue":
        agent.follow_up(text)
    else:
        agent.steer(text)


def demote_lane(controller: ChatController, lane: PendingLane, texts: list[str]) -> None:
    """Park an undelivered lane's texts as visible queue rows (nothing lost)."""
    if not texts:
        return
    controller._pending_queue.remove_lane(lane)
    for text in texts:
        controller._add_pending(text, [], "queue")
    controller._notify()


async def _settle_continuation(
    controller: ChatController, termination: str | None
) -> bool:
    """Decide whether the turn continues after a clean run ended.

    Two things extend it: a background result nobody collected, and user input
    that arrived too late to be injected mid-run. A non-stop ending demotes the
    steer instead of retrying it, and never wakes for a background result.
    """
    continuation = False
    if termination == "stop" and (
        await controller.runtime.agent.wake_for_background_results()
    ):
        continuation = True
        controller._notify()
    if controller.runtime.agent.pending_steering:
        if termination == "stop":
            continuation = True
        else:
            controller._demote_steering()
    if controller.runtime.agent.pending_follow_up and termination != "stop":
        # A clean stop drains them inside the loop; any other ending leaves
        # them unread, so demote to a visible queue row instead of stranding
        # them on the agent for some later turn to pick up.
        controller._demote_continuations()
    return continuation
