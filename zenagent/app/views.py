"""UI-agnostic view models derived from the message transcript."""

from __future__ import annotations

import json
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Literal, Protocol

from zenagent.app.commands.skill import parse_skill_display
from zenagent.app.context import ContextReport
from zenagent.app.sessions.records import is_compaction, is_tool_end
from zenagent.attachments import images_to_wire
from zenagent.clock import now_ms
from zenagent.events import AgentEvent
from zenagent.types import (
    AssistantMessage,
    Cost,
    ImageContent,
    Message,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)

__all__ = [
    "GoalView",
    "JobLike",
    "JobLogView",
    "JobStatusView",
    "JobView",
    "MessageView",
    "PendingLane",
    "PendingMessage",
    "RunStatus",
    "SubagentView",
    "ToolCallStatus",
    "ToolCallView",
    "TranscriptBuilder",
    "TranscriptNotice",
    "TranscriptView",
    "args_preview",
    "job_views",
    "last_request_usage",
    "messages_to_views",
    "settle_tool_status",
    "sort_jobs",
    "usage_total",
    "user_view",
]

_PREVIEW_LIMIT = 120


@dataclass
class MessageView:
    """A rendered user/assistant/skill turn (text plus optional thinking)."""

    kind: Literal["user", "assistant", "skill"]
    text: str
    #: For ``kind == "skill"``: the user's arguments and the injected body.
    skill_args: str | None = None
    skill_body: str | None = None
    thinking: str | None = None
    #: ``time.monotonic()`` when the current reasoning block started; None when
    #: the model is not reasoning (history replay has no timing at all).
    thinking_started_at: float | None = None
    #: Finished reasoning seconds for this turn; None when timing is unknown.
    thinking_seconds: float | None = None
    #: Epoch seconds of the stored message; 0 for a live row with no
    #: canonical message yet.
    timestamp: int = 0
    #: True when the user message arrived through the steering channel.
    steering: bool = False
    #: True when the message starts a goal continuation turn.
    goal: bool = False
    #: Stable row identity inside one append-only session (``v{n}``); a
    #: rewrite/fork/compact starts a new id space.
    id: str = ""
    #: Assistant metadata (empty/None for user and skill rows).
    model: str = ""
    provider: str = ""
    usage: Usage | None = None
    duration_ms: int | None = None
    #: Epoch ms of the first streamed delta (the TTFT anchor); None when the
    #: provider never streamed or the record predates the field.
    first_token_at: int | None = None
    #: True when a finished background job's result was injected as this row.
    #: The UI draws it as a work card instead of a user bubble; ``text`` keeps
    #: the whole block so a row written by an older build still renders.
    background: bool = False
    background_job: str = ""
    background_status: str = ""
    #: ``exit 0 · 42.0s`` — the attributes worth showing on the card, joined.
    background_meta: str = ""
    #: The payload alone, tags and provenance line stripped.
    background_body: str = ""


#: The provenance line :func:`zenagent.agent.background_result` puts first in
#: the block; it is chrome, not payload.
_BACKGROUND_PREAMBLE_PREFIX = "[background result"

_OPEN = "<background-result "
_CLOSE = "</background-result>"


def parse_background_block(text: str) -> dict[str, str] | None:
    """Split a ``<background-result>`` block into its parts, or ``None``.

    Returns ``job``, ``status``, ``meta`` (the human bits of the attributes)
    and ``body`` — the payload with the tags and the provenance line removed,
    and the defanged terminator put back, so the reader sees what the command
    actually printed instead of the escaping that keeps it inert.
    """
    if not text.startswith(_OPEN):
        return None
    head_end = text.find(">")
    close_at = text.rfind(_CLOSE)
    if head_end < 0 or close_at < head_end:
        return None
    attrs: dict[str, str] = {}
    for part in text[len(_OPEN) : head_end].split():
        name, _, value = part.partition("=")
        attrs[name] = value.strip('"')
    meta: list[str] = []
    if attrs.get("exit_code"):
        meta.append(f"exit {attrs['exit_code']}")
    if attrs.get("duration"):
        meta.append(attrs["duration"])
    lines = text[head_end + 1 : close_at].splitlines()
    while lines and (
        not lines[0].strip() or lines[0].startswith(_BACKGROUND_PREAMBLE_PREFIX)
    ):
        lines.pop(0)
    body = "\n".join(lines).replace("<\\/background-result", "</background-result")
    return {
        "job": attrs.get("job", ""),
        "status": attrs.get("status", ""),
        "meta": " \u00b7 ".join(meta),
        "body": body,
    }


def user_view(
    text: str,
    *,
    timestamp: int = 0,
    steering: bool = False,
    goal: bool = False,
    background: bool = False,
) -> MessageView:
    """A user turn, the compact view of an injected ``/skill:`` message, or a
    finished background result."""
    parsed = parse_background_block(text) if background else None
    if parsed is not None:
        return MessageView(
            kind="user",
            text=text,
            timestamp=timestamp,
            background=True,
            background_job=parsed["job"],
            background_status=parsed["status"],
            background_meta=parsed["meta"],
            background_body=parsed["body"],
        )
    display = parse_skill_display(text)
    if display is not None:
        return MessageView(
            kind="skill",
            text=display.name,
            skill_args=display.args,
            skill_body=display.body,
            timestamp=timestamp,
            steering=steering,
            goal=goal,
        )
    return MessageView(
        kind="user", text=text, timestamp=timestamp, steering=steering, goal=goal
    )


#: Every state a tool card can hold: the live ``running`` state plus the four
#: settled outcomes :func:`settle_tool_status` returns.
ToolCallStatus = Literal["running", "ok", "error", "interrupted", "timed_out"]


@dataclass
class ToolCallView:
    """A tool call card; history lacks duration/diff, live events fill them."""

    call_id: str
    name: str
    args_preview: str
    args: dict = field(default_factory=dict)
    #: Stable row identity inside one append-only session (``v{n}``).
    id: str = ""
    #: Structured tool-result data for UI rendering only (never persisted or sent
    #: to the model); empty on history replay, which keeps cards generic.
    details: dict = field(default_factory=dict)
    status: ToolCallStatus = "running"
    #: Last non-empty streamed output line while the tool is running
    #: (``tool_execution_update``); empty when the tool emits no progress.
    progress: str = ""
    result_text: str = ""
    #: Images the result carried (``read_image``), as wire-ready data URLs;
    #: an embedding UI renders them straight into the tool card. Empty for
    #: text-only results.
    result_images: list = field(default_factory=list)
    is_error: bool = False
    duration_ms: int | None = None
    diff: str | None = None
    #: ``time.monotonic()`` when the call started (live only; history replay has
    #: no timing). The sidebar derives a subagent's live elapsed from it.
    started_at: float | None = None
    #: Wire discriminator: transcript views dispatch on ``kind`` (MessageView
    #: carries user/assistant/skill; the tool card is ``"tool"``).
    kind: Literal["tool"] = "tool"


@dataclass
class DividerView:
    """The compaction divider, positioned inside the transcript stream.

    The display keeps pre-boundary history visible as scrollback; the divider
    marks where the model's live context was cut (the summary message follows
    it). ``tokens_before``/``reason`` come from the latest compaction record;
    UIs render their own localized label.
    """

    tokens_before: int | None = None
    reason: str | None = None
    #: Stable row identity inside one append-only session (``v{n}``).
    id: str = ""
    #: Wire discriminator: transcript views dispatch on ``kind``.
    kind: Literal["divider"] = "divider"


#: One rendered transcript row: a message turn, a tool card or the divider.
TranscriptView = MessageView | ToolCallView | DividerView


@dataclass
class GoalView:
    """Read-only goal snapshot for status bars, sidebars and RPC clients."""

    objective: str
    status: str
    check: str | None
    turns_used: int
    tokens_used: int
    wall_seconds: float
    last_verdict: str | None
    last_reason: str
    updated_at: int
    max_turns: int = 0
    max_tokens: int = 0
    max_wall_seconds: float = 0.0




@dataclass
class RunStatus:
    """Snapshot the status bar renders."""

    model_id: str
    thinking: str | None
    running: bool
    #: True while a compaction (manual or automatic) owns the agent; the
    #: frontend tells it apart from a running turn.
    compacting: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    #: Cache-read share of prompt tokens, normalized per provider dialect by
    #: ``app.support.cache_hit_ratio``; None when nothing was cached.
    cache_hit_ratio: float | None = None
    cost: float = 0.0
    context_used: int = 0
    context_window: int = 0
    follow_ups: int = 0
    steering: int = 0
    #: Follow-ups the kernel will inject when the running turn stops — they
    #: extend the same run instead of starting a new one (``follow_ups`` is the
    #: next-run queue, ``steering`` interrupts after the tool round).
    continuing: int = 0
    #: Wall-clock time of the most recent turn and the output tokens it produced;
    #: both 0 before the first finished turn (the segments hide themselves).
    turn_ms: int = 0
    turn_output_tokens: int = 0
    #: Provider failure from the most recent run; the TUI keeps this on screen
    #: until it is dismissed or the next run starts.
    last_error: str = ""
    session_name: str = ""
    cwd: str = ""
    mode: str = ""
    git_branch: str = ""
    #: Working-tree change counts (staged / modified / untracked) for the status
    #: band; all zero when git is unavailable or the cwd is not a repository.
    git_staged: int = 0
    git_dirty: int = 0
    git_untracked: int = 0
    #: Current todo list as the tool's canonical phase details (``todo``
    #: ``details["phases"]`` / the ``<session>.todo.json`` sidecar); the TUI HUD
    #: renders it and hides itself while it is empty. Plain dicts keep this
    #: UI-agnostic module free of tool imports.
    todos: list[dict] = field(default_factory=list)
    #: Spend/usage attributed to ``task`` subagents this session (kept apart
    #: from the parent's own cost).
    subagent_cost: float = 0.0
    subagent_tokens: int = 0
    #: Pending user input the frontend renders above the composer: follow-ups
    #: waiting for the run to end (``queue``) and messages waiting for the next
    #: step boundary inside the running turn (``steer``).
    pending: list[PendingMessage] = field(default_factory=list)
    #: Background jobs (``bash async``) known to the session; running ones first,
    #: then newest finished. The sidebar caps the rendered rows.
    jobs: list[JobView] = field(default_factory=list)
    #: ``task`` subagents: the live one plus recent persisted ones, newest first.
    subagents: list[SubagentView] = field(default_factory=list)
    #: ``call_id`` of the subagent currently running, when there is one.
    active_subagent: str | None = None
    #: Context-window composition (measured total, estimated slices).
    context: ContextReport | None = None
    #: Session goal snapshot; None when the session has no goal.
    goal: GoalView | None = None

    def to_wire(self) -> dict:
        """The whole snapshot as JSON-ready data.

        Frontends that mirror this over a protocol (the RPC) send *this* rather
        than re-listing fields: a new field then reaches every client on the
        commit that adds it, instead of waiting for someone to remember.
        """
        return asdict(self)


#: Delivery lane of a pending message: ``queue`` waits for the run to end,
#: ``steer`` is injected after the current tool round of the running turn,
#: ``continue`` is injected when the running turn would otherwise stop.
PendingLane = Literal["queue", "steer", "continue"]


@dataclass(frozen=True)
class PendingMessage:
    """One user message waiting to be delivered, as the dock band renders it."""

    id: int
    lane: PendingLane
    text: str
    #: Number of images travelling with the message (only the queue lane can
    #: carry them; the steering channel is text-only).
    images: int = 0
    #: ``time.time()`` epoch seconds, for ordering/diagnostics.
    created_at: float = 0.0


#: Job states the sidebar renders; mirrors ``zenagent.tools.jobs.JobStatus``.
JobStatusView = Literal["running", "ok", "failed", "timed_out"]


@dataclass(frozen=True)
class JobView:
    """One background job as the sidebar renders it."""

    id: str
    command: str
    status: JobStatusView
    #: ``time.time()`` epoch seconds; the UI derives live elapsed itself.
    started_at: float
    duration_ms: int | None
    exit_code: int | None


@dataclass(frozen=True)
class JobLogView:
    """A background job's bounded log, for the read-only overlay."""

    id: str
    command: str
    status: str
    duration_ms: int | None
    exit_code: int | None
    output: str
    truncated: bool = False


@dataclass(frozen=True)
class SubagentView:
    """One ``task`` subagent: a live card or a persisted transcript's meta."""

    call_id: str
    name: str
    status: Literal["running", "ok", "error", "aborted", "truncated", "interrupted"]
    duration_ms: int
    cost: float
    tokens: int
    #: False for replayed/missing transcripts: the sidebar row is not clickable.
    has_transcript: bool = False
    #: True when the persisted transcript was cut by the per-file cap.
    transcript_truncated: bool = False


@dataclass(frozen=True)
class TranscriptNotice:
    """An out-of-band line a controller wants rendered (divider, info notice)."""

    kind: Literal["divider", "info"]
    text: str
    #: Where the notice came from; ``"compaction"`` notices are persisted as
    #: records and excluded from the RPC snapshot to avoid a double divider.
    source: str = ""


def args_preview(arguments: dict) -> str:
    """Compact one-line argument summary for tool cards."""
    text = json.dumps(arguments, ensure_ascii=False)
    if len(text) > _PREVIEW_LIMIT:
        return text[: _PREVIEW_LIMIT - 3] + "..."
    return text


def _text_of(content) -> str:
    parts: list[str] = []
    for block in content:
        if isinstance(block, TextContent):
            parts.append(block.text)
        elif isinstance(block, ImageContent):
            parts.append(f"[image {block.mime_type}]")
    return "\n".join(part for part in parts if part)


def settle_tool_status(
    is_error: bool, details: dict | None
) -> Literal["ok", "error", "timed_out", "interrupted"]:
    """The status a finished call shows, from its result.

    ``is_error`` stays False for a command that exits non-zero or gets killed
    (``bash.py``'s contract: command failure is information, not an agent
    error), so the *card* would claim ``ok`` for a command that timed out or was
    stopped mid-flight. A killed process is reported as ``timed_out`` when the
    deadline did it and ``interrupted`` when it was stopped otherwise (an abort,
    or a signal from outside — both leave a negative exit code).
    """
    if is_error:
        return "error"
    details = details or {}
    exit_code = details.get("exit_code")
    if details.get("timed_out"):
        return "timed_out"
    if details.get("aborted"):
        return "interrupted"
    if isinstance(exit_code, int) and exit_code < 0:
        return "interrupted"
    return "ok"


def _apply_tool_records(
    views: list[TranscriptView], records: list[dict] | None
) -> None:
    """Hydrate cards from ``tool_end`` records; unknown calls are ignored."""
    cards = {view.call_id: view for view in views if isinstance(view, ToolCallView)}
    for record in records or ():
        if not is_tool_end(record):
            continue
        call_id = record.get("call_id")
        if not isinstance(call_id, str):
            continue
        card = cards.get(call_id)
        if card is None:
            continue
        duration = record.get("duration_ms")
        if isinstance(duration, int):
            card.duration_ms = duration
        details = record.get("details")
        if isinstance(details, dict):
            card.details = dict(details)
            diff = details.get("diff")
            card.diff = diff if isinstance(diff, str) and diff else None
            card.status = settle_tool_status(card.is_error, card.details)


def messages_to_views(
    messages: list[Message],
    records: list[dict] | None = None,
    *,
    divider_at: int | None = None,
    divider_tokens: int | None = None,
    divider_reason: str | None = None,
) -> list[TranscriptView]:
    """Convert stored messages into view models, pairing calls with results.

    ``divider_at`` is a message index (the replay cut): the compaction divider
    is inserted before that message's rows, so pre-boundary history stays
    visible as scrollback while still marking the cut.
    """
    views: list[TranscriptView] = []
    cards: dict[str, ToolCallView] = {}
    paired: set[str] = set()
    divider = (
        DividerView(tokens_before=divider_tokens, reason=divider_reason)
        if divider_at is not None
        else None
    )

    for index, message in enumerate(messages):
        if divider is not None and index == divider_at:
            views.append(divider)
        if isinstance(message, UserMessage):
            text = (
                message.content
                if isinstance(message.content, str)
                else _text_of(message.content)
            )
            views.append(
                user_view(
                    text,
                    timestamp=message.timestamp,
                    steering=message.steering,
                    goal=message.goal,
                    background=message.background,
                )
            )
        elif isinstance(message, AssistantMessage):
            text = _text_of(message.content)
            thinking = "\n".join(
                block.thinking
                for block in message.content
                if isinstance(block, ThinkingContent) and block.thinking
            )
            if text or thinking:
                views.append(
                    MessageView(
                        kind="assistant",
                        text=text,
                        thinking=thinking or None,
                        timestamp=message.timestamp,
                        model=message.model,
                        provider=message.provider,
                        usage=message.usage,
                        duration_ms=message.duration_ms,
                    )
                )
            for block in message.content:
                if not isinstance(block, ToolCall):
                    continue
                card = ToolCallView(
                    call_id=block.id,
                    name=block.name,
                    args_preview=args_preview(block.arguments),
                    args=block.arguments,
                )
                cards[block.id] = card
                views.append(card)
        elif isinstance(message, ToolResultMessage):
            result_card = cards.get(message.tool_call_id)
            if result_card is None:
                continue  # orphan result from a compacted/torn history
            paired.add(message.tool_call_id)
            result_card.result_text = _text_of(message.content)
            result_card.result_images = images_to_wire(message.content)
            result_card.is_error = message.is_error
            result_card.status = settle_tool_status(message.is_error, result_card.details)

    for call_id, card in cards.items():
        if call_id not in paired and card.status == "running":
            card.status = "interrupted"
    _apply_tool_records(views, records)
    for position, view in enumerate(views, start=1):
        view.id = f"v{position}"
    return views


class JobLike(Protocol):
    """The slice of ``zenagent.tools.jobs.Job`` the sidebar renders."""

    id: str
    command: str
    status: JobStatusView
    started_at: float
    duration_ms: int | None
    exit_code: int | None


def job_views(jobs: Iterable[JobLike]) -> list[JobView]:
    """Map ``JobManager`` entries to UI-neutral views (duck-typed)."""
    return [
        JobView(
            id=str(job.id),
            command=str(job.command),
            status=job.status,
            started_at=float(job.started_at),
            duration_ms=job.duration_ms,
            exit_code=job.exit_code,
        )
        for job in jobs
    ]


def sort_jobs(views: list[JobView]) -> list[JobView]:
    """Running jobs first, then the most recently started finished ones."""
    return sorted(views, key=lambda view: (view.status != "running", -view.started_at))


def last_request_usage(messages: list[Message]) -> Usage | None:
    """Usage of the newest assistant message: the last real model request.

    A transcript alone can size the context (a resumed session has no live
    guard usage yet); summing every turn would report the session's spend, not
    what the next request carries.
    """
    for message in reversed(messages):
        if isinstance(message, AssistantMessage):
            return message.usage
    return None


def usage_total(messages: list[Message]) -> Usage:
    """Sum usage across every assistant message in the transcript."""
    total = Usage()
    for message in messages:
        if not isinstance(message, AssistantMessage):
            continue
        usage = message.usage
        total.input += usage.input
        total.output += usage.output
        total.cache_read += usage.cache_read
        total.cache_write += usage.cache_write
        total.cost = Cost(
            input=total.cost.input + usage.cost.input,
            output=total.cost.output + usage.cost.output,
            cache_read=total.cost.cache_read + usage.cost.cache_read,
            cache_write=total.cost.cache_write + usage.cost.cache_write,
            total=total.cost.total + usage.cost.total,
        )
    return total


class TranscriptBuilder:
    """``AgentEvent`` → ``MessageView`` / ``ToolCallView``.

    The parent transcript and a subagent's transcript are the same shape, so
    the event→view mapping lives here once. A frontend repaints when
    :meth:`apply` returns True; ``current`` is the live assistant row until
    ``message_end`` (or :meth:`finalize` when a run dies mid-stream).
    """

    def __init__(self) -> None:
        self.views: list[TranscriptView] = []
        self.cards: dict[str, ToolCallView] = {}
        self.current: MessageView | None = None
        self._next_id = 1

    # -- lifecycle ----------------------------------------------------------

    def reset(self) -> None:
        self.views.clear()
        self.cards.clear()
        self.current = None
        self._next_id = 1

    def load(
        self,
        messages: list[Message],
        records: list[dict] | None = None,
        *,
        divider_at: int | None = None,
    ) -> None:
        """Start over from a stored transcript (session switch / resume).

        ``divider_at`` is the replay cut's message index (``Session.segment_start``);
        ``None`` draws no divider. The divider's tokens and reason come from the
        latest compaction record.
        """
        tokens_before = None
        reason = None
        if divider_at is not None:
            for record in records or ():
                if not is_compaction(record):
                    continue
                raw = record.get("tokensBefore")
                tokens_before = raw if isinstance(raw, int) else None
                raw_reason = record.get("reason")
                reason = raw_reason if isinstance(raw_reason, str) else None
        self.views = messages_to_views(
            messages,
            records,
            divider_at=divider_at,
            divider_tokens=tokens_before,
            divider_reason=reason,
        )
        self.cards = {
            view.call_id: view for view in self.views if isinstance(view, ToolCallView)
        }
        self.current = None
        self._next_id = len(self.views) + 1

    def finalize(self) -> None:
        """Close a live row left behind by an abort or provider error."""
        if self.current is not None:
            view = self.current
            self._finish_thinking(view)
            if not view.text and not view.thinking:
                self.views[:] = [item for item in self.views if item is not view]
            self.current = None
        for card in self.cards.values():
            if card.status == "running":
                card.status = "interrupted"

    def _append(self, view: TranscriptView) -> None:
        view.id = f"v{self._next_id}"
        self._next_id += 1
        self.views.append(view)

    # -- events -------------------------------------------------------------

    def apply(self, event: AgentEvent) -> bool:
        """Apply one agent event; True when the transcript visibly changed."""
        if event.type == "message_start" and event.message is not None:
            self._message_start(event.message)
        elif event.type == "message_update" and event.assistant_event is not None:
            self._assistant_event(event.assistant_event)
        elif event.type == "message_end" and isinstance(
            event.message, AssistantMessage
        ):
            self._message_end(event.message)
        elif event.type == "tool_execution_start":
            card = ToolCallView(
                call_id=event.tool_call_id or "",
                name=event.tool_name or "?",
                args_preview=args_preview(event.args or {}),
                args=event.args or {},
                status="running",
                # The loop stamps the wall clock; an event built without one
                # (tests, embedders) still gets a usable start rather than None,
                # because a live card is expected to have one.
                started_at=event.started_at or now_ms(),
            )
            self.cards[card.call_id] = card
            self._append(card)
        elif event.type == "tool_execution_update":
            pending = self.cards.get(event.tool_call_id or "")
            if pending is None or pending.status != "running" or event.partial_result is None:
                return False
            pending.progress = _progress_line(event.partial_result)
        elif event.type == "tool_execution_end":
            finished = self.cards.get(event.tool_call_id or "")
            details = dict(getattr(event.result, "details", None) or {})
            if finished is not None:
                finished.is_error = bool(event.is_error)
                finished.status = settle_tool_status(finished.is_error, details)
                finished.result_text = _result_text(event.result)
                finished.result_images = images_to_wire(getattr(event.result, "content", None))
                finished.details = details
                diff = details.get("diff")
                finished.diff = diff if isinstance(diff, str) and diff else None
                finished.duration_ms = event.duration_ms
        else:
            return False
        return True

    # -- internals ----------------------------------------------------------

    def _message_start(self, message) -> None:
        if isinstance(message, UserMessage):
            self._append(
                user_view(
                    _user_text(message),
                    timestamp=message.timestamp,
                    steering=message.steering,
                    goal=message.goal,
                    background=message.background,
                )
            )
        elif isinstance(message, AssistantMessage):
            self.current = MessageView(kind="assistant", text="")
            self._apply_metadata(self.current, message)
            self._append(self.current)

    @staticmethod
    def _apply_metadata(view: MessageView, message: AssistantMessage) -> None:
        view.timestamp = message.timestamp
        view.model = message.model
        view.provider = message.provider
        view.usage = message.usage
        view.duration_ms = message.duration_ms
        view.first_token_at = message.first_token_at

    def _message_end(self, message: AssistantMessage) -> None:
        if self.current is None:
            return
        # Reasoning always ends before the message does, even when the provider
        # never sends thinking_end (fake streams, aborts).
        self._finish_thinking(self.current)
        # Canonicalize from the final message: some providers (and fake streams)
        # deliver the whole text in the terminal message only.
        self.current.text = _assistant_text(message)
        self.current.thinking = _assistant_thinking(message) or self.current.thinking
        self._apply_metadata(self.current, message)
        if not self.current.text and not self.current.thinking:
            self.views[:] = [view for view in self.views if view is not self.current]
        self.current = None

    def _assistant_event(self, assistant_event) -> None:
        kind = assistant_event.type
        if kind in ("thinking_start", "thinking_delta"):
            if self.current is not None:
                self._begin_thinking(self.current)
                if assistant_event.delta:
                    self.current.thinking = (
                        self.current.thinking or ""
                    ) + assistant_event.delta
        elif kind == "thinking_end":
            if self.current is not None:
                self._finish_thinking(self.current)
        elif kind in ("text_start", "text_delta"):
            if self.current is None:
                if not assistant_event.delta:
                    return
                self.current = MessageView(kind="assistant", text="")
                self._append(self.current)
            # The answer starting is what ends the reasoning block.
            self._finish_thinking(self.current)
            if assistant_event.delta:
                self.current.text += assistant_event.delta
        # toolcall_end: cards are appended on tool_execution_start instead.

    @staticmethod
    def _begin_thinking(view: MessageView) -> None:
        """Start the clock for a reasoning block (a turn may have several)."""
        if view.thinking_started_at is not None:
            return
        if view.thinking_seconds is None:
            view.thinking_seconds = 0.0
        view.thinking_started_at = time.monotonic()

    @staticmethod
    def _finish_thinking(view: MessageView) -> None:
        started = view.thinking_started_at
        if started is None:
            return
        view.thinking_seconds = (view.thinking_seconds or 0.0) + (
            time.monotonic() - started
        )
        view.thinking_started_at = None


def _assistant_text(message: AssistantMessage) -> str:
    return "\n".join(
        block.text
        for block in message.content
        if isinstance(block, TextContent) and block.text
    )


def _assistant_thinking(message: AssistantMessage) -> str | None:
    text = "\n".join(
        block.thinking
        for block in message.content
        if isinstance(block, ThinkingContent) and block.thinking
    )
    return text or None


def _user_text(message: UserMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if isinstance(block, TextContent):
            parts.append(block.text)
        elif isinstance(block, ImageContent):
            parts.append(f"[image {block.mime_type}]")
    return "\n".join(parts)


def _progress_line(result) -> str:
    """Last non-empty streamed line, collapsed and bounded for a tool card."""
    content = getattr(result, "content", None) or []
    text = "\n".join(block.text for block in content if isinstance(block, TextContent))
    lines = [
        "".join(ch if ch.isprintable() else " " for ch in line).strip()
        for line in text.splitlines()
    ]
    lines = [line for line in lines if line]
    if not lines:
        return ""
    return lines[-1][:120]


def _result_text(result) -> str:
    content = getattr(result, "content", None) or []
    texts = [block.text for block in content if isinstance(block, TextContent)]
    return "\n".join(texts)
