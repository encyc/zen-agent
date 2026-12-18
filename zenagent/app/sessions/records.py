"""The session side-channel record vocabulary.

One session file tells the whole story: normal messages are transcript lines,
and interleaved flat records (``{"type": ..., "timestamp": ..., ...}``) carry
the facts the messages cannot — where the run started and why it ended, which
transient failures were retried, when the permission mode changed, what each
tool call cost and returned, when the context was compacted.

This module is the single owner of that vocabulary: the type constants, one
builder per kind, the read predicates, and the predicate that decides which
records still describe a transcript after a rewrite. The kernel
(:mod:`zenagent.agent.session`) only knows the *structure* — a record that
carries a ``call_id`` follows the calls that still exist — never a record kind.

Everything here is best-effort on the write path: :meth:`Session.append_meta`
swallows ``OSError``, so observability can never abort a run.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

from zenagent.agent.blob_store import BlobStore, blob_root_for
from zenagent.agent.session import Session
from zenagent.clock import now_ms
from zenagent.types import (
    AssistantMessage,
    Message,
    TextContent,
    ToolCall,
    ToolResultMessage,
)

__all__ = [
    "AUTOMATION",
    "BRANCH",
    "COMPACTION",
    "COMPACTION_COMMIT",
    "GOAL",
    "KINDS",
    "MODE",
    "RETRY",
    "RUN_END",
    "RUN_START",
    "SYNTHESIZED_RESULT_TEXT",
    "TOOL_DETAILS_LIMIT",
    "TOOL_DIFF_MAX_LINES",
    "TOOL_END",
    "automation_claim",
    "automation_origin",
    "automation_start",
    "bound_details",
    "branch",
    "branch_window",
    "cached_origin",
    "claim_if_automation",
    "compaction",
    "compaction_commit",
    "drop_orphan_tool_results",
    "goal",
    "is_automation",
    "is_branch",
    "is_compaction",
    "is_goal",
    "is_tool_end",
    "keep_for_rewrite",
    "mode",
    "open_session",
    "record_type",
    "repair_interrupted_run",
    "retry",
    "run_end",
    "run_start",
    "session_origin",
    "tool_end",
    "tool_start",
]

#: A call began: its wall clock, so a trace can place the span after the fact.
TOOL_START = "tool_start"
#: A completed tool call: duration, error flag and bounded UI details.
TOOL_END = "tool_end"
#: A context compaction: how many tokens it replaced and where it came from.
COMPACTION = "compaction"
#: A completed compaction block: the boundary before it is now committed.
COMPACTION_COMMIT = "compaction_commit"
#: One full goal snapshot; the last one in the file wins.
GOAL = "goal"
#: A run began (the boundary the transcript itself cannot express).
RUN_START = "run_start"
#: A run ended: termination reason, turns, wall clock and the last error.
RUN_END = "run_end"
#: One swallowed transient provider failure.
RETRY = "retry"
#: The permission mode the session switched to.
MODE = "mode"
#: A durable rewind branch: the live replay rescope and how much was abandoned.
BRANCH = "branch"
#: An automation round's boundary in the session: ``start`` marks a run
#: session (hidden from the sidebar until the user claims it with a prompt).
AUTOMATION = "automation"

#: Record kinds this version defines. Anything else is carried verbatim by a
#: transcript rewrite (see ``keep_for_rewrite``).
KNOWN_KINDS = frozenset(
    {
        TOOL_START,
        TOOL_END,
        COMPACTION,
        COMPACTION_COMMIT,
        GOAL,
        RUN_START,
        RUN_END,
        RETRY,
        MODE,
        BRANCH,
    }
)

#: Every kind this build writes. Unknown kinds are read back untouched but are
#: never carried into a rewritten transcript.
KINDS = (
    TOOL_START,
    TOOL_END,
    COMPACTION,
    COMPACTION_COMMIT,
    GOAL,
    RUN_START,
    RUN_END,
    RETRY,
    MODE,
    BRANCH,
)

#: Serialized cap for one ``tool_end`` record's ``details`` (UI-only payload).
TOOL_DETAILS_LIMIT = 16_384

#: Line cap for a stored diff before it is written to the session file.
TOOL_DIFF_MAX_LINES = 400


def record_type(record: dict) -> str | None:
    """The record's ``type``, or ``None`` when the line is not a record."""
    kind = record.get("type")
    return kind if isinstance(kind, str) else None


def is_tool_end(record: dict) -> bool:
    return record_type(record) == TOOL_END


def is_compaction(record: dict) -> bool:
    return record_type(record) == COMPACTION


def is_goal(record: dict) -> bool:
    return record_type(record) == GOAL


def branch(cut: int, skip: int, *, call: str = "", goal: str = "") -> dict:
    """One ``branch`` record: the live replay keeps ``messages[:cut]`` plus
    everything appended after this record; ``skip`` messages were abandoned
    and stay in the file as the audit trail. ``call`` names the rewind tool
    call whose own result must leave the projection with the abandoned span
    (in-memory and replayed views must never drift)."""
    record: dict = {"type": BRANCH, "cut": int(cut), "skip": int(skip)}
    if call:
        record["call"] = call
    if goal:
        record["goal"] = goal
    return record


def is_branch(record: dict) -> bool:
    return record_type(record) == BRANCH


# -- automation origin -----------------------------------------------------


def automation_start(
    *, task_id: str, title: str, run_id: str, run_number: int, at: int
) -> dict:
    """One run session's birth record: written before the round's prompt."""
    return {
        "type": AUTOMATION,
        "kind": "start",
        "taskId": task_id,
        "title": title,
        "runId": run_id,
        "runNumber": int(run_number),
        "at": int(at),
    }


def automation_claim(*, at: int) -> dict:
    """The user spoke in a run session: it is a conversation now, not a log."""
    return {"type": AUTOMATION, "kind": "claim", "at": int(at)}


def is_automation(record: dict) -> bool:
    return record_type(record) == AUTOMATION


def automation_origin(records_list: list[dict]) -> str:
    """``"automation"`` while the session is an unclaimed run, else ``""``.

    A ``claim`` wins permanently: once the user has spoken here, later
    ``start`` records (which the one-session-per-round design never produces)
    cannot re-hide the session.
    """
    claimed = False
    origin = ""
    for record in records_list:
        if record_type(record) != AUTOMATION:
            continue
        kind = record.get("kind")
        if kind == "claim":
            claimed = True
            origin = ""
        elif kind == "start" and not claimed:
            origin = "automation"
    return origin


def session_origin(path: Path) -> str:
    """Read one session file's automation records; ``""`` for anything unreadable."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except (OSError, UnicodeDecodeError):
        return ""
    marks: list[dict] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict) and is_automation(payload):
            marks.append(payload)
    return automation_origin(marks)


#: ``(path, size, mtime_ns)`` → origin. A listing reads every transcript
#: anyway, but the origin scan runs per row per poll; the stat key makes an
#: appended claim (or a cleaned-up run session) re-read on the next change.
_ORIGIN_CACHE: dict[tuple[str, int, int], str] = {}


def cached_origin(path: Path) -> str:
    """``session_origin`` behind a stat-keyed cache.

    The claim path (every prompt in a run session) and the listings both ask;
    a transcript only ever grows, so ``(path, size, mtime_ns)`` is a sound
    invalidation key and an appended claim re-reads exactly once.
    """
    try:
        stat = path.stat()
    except OSError:
        return ""
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    hit = _ORIGIN_CACHE.get(key)
    if hit is not None:
        return hit
    origin = session_origin(path)
    if len(_ORIGIN_CACHE) > 4096:
        _ORIGIN_CACHE.clear()
    _ORIGIN_CACHE[key] = origin
    return origin


def claim_if_automation(session: Session) -> bool:
    """Append the claim record on an unclaimed run session; ``True`` then.

    Called from the prompt path before the first submit lands, so the claim
    is on disk before any conversation follows it. The disk is the
    authority: a session object that has not hydrated its records yet must
    still claim correctly. The read goes through the stat-keyed origin
    cache — this runs on EVERY prompt, and a transcript only grows, so the
    cache is sound and the hot path costs one stat.
    """
    if cached_origin(session.path) != "automation":
        return False
    session.append_meta(automation_claim(at=int(time.time())))
    return True


def drop_orphan_tool_results(messages: list[Message]) -> list[Message]:
    """Drop tool results whose tool call is no longer in ``messages``.

    A replay projection (branch window, rewind) can cut a tool call out of the
    transcript while its result survives — a provider rejects a result whose
    call is missing, so every projection applies this same rule and the live
    and replayed views stay equal.
    """
    call_ids = {
        block.id
        for message in messages
        if isinstance(message, AssistantMessage)
        for block in message.content
        if isinstance(block, ToolCall)
    }
    kept = [
        message
        for message in messages
        if not (
            isinstance(message, ToolResultMessage)
            and message.tool_call_id not in call_ids
        )
    ]
    return kept if len(kept) != len(messages) else messages


def branch_window(record: dict, messages: list) -> list | None:
    """The structural selector behind ``Session(window=...)`` for branches.

    Returns the projected replay — head before the cut, abandoned span
    dropped, orphaned tool results removed — or ``None`` when the record is
    not a branch or its positions no longer fit (a torn or corrupt record must
    never lose the transcript).
    """
    if record_type(record) != BRANCH:
        return None
    cut = record.get("cut")
    skip = record.get("skip")
    if not isinstance(cut, int) or not isinstance(skip, int):
        return None
    if cut < 0 or skip < 1 or cut + skip > len(messages):
        return None
    return drop_orphan_tool_results([*messages[:cut], *messages[cut + skip :]])


def _json_size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


def _clip_diff(diff: str, budget: int) -> str:
    """Whole leading lines of ``diff`` that still serialize inside ``budget``."""
    kept: list[str] = []
    size = 2
    for line in diff.splitlines():
        size += len(json.dumps(line, ensure_ascii=False)) + 1
        if size > budget:
            break
        kept.append(line)
    return "\n".join(kept)


def bound_details(details: dict | None) -> dict:
    """Bound a tool's UI details: diff line cap, then a serialized size cap.

    The diff is what the cards draw, so it goes last and only shortened:
    ``edit_file``/``write_file`` also carry the whole ``old_text``/``new_text``
    pair, and those are dropped first so a large file keeps its diff.
    """
    data = dict(details or {})
    diff = data.get("diff")
    if isinstance(diff, str):
        lines = diff.splitlines()
        if len(lines) > TOOL_DIFF_MAX_LINES:
            data["diff"] = "\n".join(lines[:TOOL_DIFF_MAX_LINES])
            data["diff_truncated"] = True
    while _json_size(data) > TOOL_DETAILS_LIMIT:
        key = max(
            (
                name
                for name in data
                if name != "diff"
                and name not in ("diff_truncated", "details_truncated")
            ),
            key=lambda name: _json_size(data[name]),
            default=None,
        )
        if key is not None:
            data.pop(key)
            data["details_truncated"] = True
            continue
        current = data.get("diff")
        if not isinstance(current, str):
            data.pop("diff", None)
            data["diff_truncated"] = True
            continue
        clipped = _clip_diff(current, TOOL_DETAILS_LIMIT // 2)
        if clipped == current:
            data.pop("diff")
        else:
            data["diff"] = clipped
        data["diff_truncated"] = True
    return data


def tool_end(
    call_id: str,
    tool_name: str,
    duration_ms: int | None,
    is_error: bool,
    details: dict | None,
) -> dict:
    """One ``tool_end`` record; ``append_meta`` stamps the timestamp."""
    record: dict = {
        "type": TOOL_END,
        "call_id": call_id,
        "tool_name": tool_name,
        "is_error": bool(is_error),
    }
    if duration_ms is not None:
        record["duration_ms"] = int(duration_ms)
    bounded = bound_details(details)
    if bounded:
        record["details"] = bounded
    return record


def tool_start(call_id: str, tool_name: str, started_at: int) -> dict:
    """One ``tool_start`` record: when the call began (wall clock, ms).

    Pairs with ``tool_end`` so a trace can draw the call's span after the fact;
    ``tool_end`` alone gives the duration but no position on the clock.
    """
    return {
        "type": TOOL_START,
        "call_id": call_id,
        "tool_name": tool_name,
        "started_at": int(started_at),
    }


def goal(state: dict | None) -> dict:
    """One complete goal snapshot; ``None`` clears the session's goal."""
    return {"type": GOAL, "goal": state}


def compaction(
    tokens_before: int,
    reason: str,
    *,
    kept: int = 0,
    commit_id: str | None = None,
) -> dict:
    """One ``compaction`` record: the replay boundary and its divider.

    ``kept`` counts the recent-tail messages that stayed in context after the
    cut (0 = the pre-tail full-summarize behavior).
    """
    record = {
        "type": COMPACTION,
        "tokensBefore": int(tokens_before),
        "reason": reason,
        "kept": int(kept),
    }
    if commit_id is not None:
        record["commitId"] = commit_id
        record["pending"] = True
    return record


def compaction_commit(commit_id: str) -> dict:
    """Mark the preceding pending compaction block as fully written."""
    return {"type": COMPACTION_COMMIT, "commitId": commit_id}


def _committed_compaction_ids(records_list: list[dict]) -> set[str]:
    return {
        commit_id
        for record in records_list
        if record_type(record) == COMPACTION_COMMIT
        and isinstance((commit_id := record.get("commitId")), str)
    }


def _compaction_is_effective(record: dict, committed: set[str]) -> bool:
    if record_type(record) != COMPACTION:
        return False
    if record.get("pending") is True:
        commit_id = record.get("commitId")
        return isinstance(commit_id, str) and commit_id in committed
    return True


def _kept_after_last_compaction(records_list: list[dict]) -> int | None:
    """The ``kept`` tail of the newest compaction record, when it has one."""
    committed = _committed_compaction_ids(records_list)
    for record in reversed(records_list):
        if not _compaction_is_effective(record, committed):
            continue
        kept = record.get("kept")
        return kept if isinstance(kept, int) and not isinstance(kept, bool) else None
    return None


class _ReplaySession(Session):
    """A session whose replay also checks that the boundary's tail is complete.

    ``compact`` writes the boundary record first and the kept tail after it,
    one fsynced line at a time. A process killed in that window leaves a
    boundary followed by the summary and only part of the tail; boundary-aware
    replay would then return "summary + the few lines that made it" and the
    rest of the conversation would vanish from the model's context while still
    sitting in the file.

    The record itself says how many tail messages there should be
    (``kept``), so an incomplete segment is detectable: when it holds fewer
    than ``1 + kept`` messages the boundary did not finish, and replay falls
    back to the whole file (nothing is lost; the summary simply stays inline
    as a normal message).
    """

    def load(self) -> list[Message]:
        messages = super().load()
        committed = _committed_compaction_ids(self.records)
        if any(
            record_type(record) == COMPACTION
            and not _compaction_is_effective(record, committed)
            for record in self.records
        ):
            original = self.boundary
            if original is not None:
                self.boundary = lambda record: original(record) and (
                    _compaction_is_effective(record, committed)
                )
                try:
                    messages = super().load()
                finally:
                    self.boundary = original
        kept = _kept_after_last_compaction(self.records)
        if (
            kept is not None
            and self.segment_start is not None
            and len(messages) - 1 < kept
        ):
            boundary = self.boundary
            self.boundary = None
            try:
                messages = super().load()
            finally:
                self.boundary = boundary
        return messages


def open_session(
    path: Path,
    *,
    lazy: bool = False,
    cwd: Path | str | None = None,
) -> Session:
    """A session whose replay cuts at compaction boundaries (model context).

    Every context consumer opens sessions through this — resume, switch, undo,
    retry seed the Agent from the compacted segment only — while listings,
    titles and export keep the whole file (bare ``Session``). The display reads
    the full view and positions the divider from ``Session.segment_start``.
    Branch records rescope the replay the same way: a durable rewind's
    abandoned span stays in the file but out of the live context. A boundary
    whose kept tail never finished writing is ignored (see
    :class:`_ReplaySession`).

    ``lazy`` is for sessions the runtime itself just created: their header and
    starting records stay in memory until the first message (see
    :meth:`Session.materialize`), so an idle launch writes no transcript.
    """
    return _ReplaySession(
        path,
        boundary=is_compaction,
        window=branch_window,
        lazy=lazy,
        cwd=cwd,
        blob_store=BlobStore(blob_root_for(path)),
    )


def run_start() -> dict:
    return {"type": RUN_START}


def run_end(
    *,
    termination: str | None,
    turns: int | None,
    duration_ms: int | None = None,
    detail: str | None = None,
) -> dict:
    record: dict = {"type": RUN_END, "termination": termination, "turns": turns}
    if duration_ms is not None:
        record["duration_ms"] = int(duration_ms)
    if detail:
        record["detail"] = detail
    return record


def retry(
    *, attempt: int, max_retries: int, delay_ms: int, error: str, model: str
) -> dict:
    return {
        "type": RETRY,
        "attempt": int(attempt),
        "max_retries": int(max_retries),
        "delay_ms": int(delay_ms),
        "error": error,
        "model": model,
    }


def mode(value: str) -> dict:
    """One ``mode`` record: the permission mode a session runs under."""
    return {"type": MODE, "mode": value}


def keep_for_rewrite(
    *, keep_tool_end: bool = True, keep_goal: bool = True
) -> Callable[[dict], bool]:
    """Predicate for :meth:`Session.carry_records` after a transcript rewrite.

    ``compaction`` records always travel (the divider still happened);
    ``goal`` records travel with undo/retry/compact, but a fork can drop them
    so a new branch does not inherit an active loop; ``tool_end`` records travel
    so cards keep their durations and diffs, unless the caller is about to drop
    the tool calls themselves. Run boundaries, retries, mode switches and
    unknown kinds are dropped: a truncated file must not claim events whose
    messages are gone.
    """

    def keep(record: dict) -> bool:
        kind = record_type(record)
        if kind in (COMPACTION, COMPACTION_COMMIT):
            return True
        if kind == GOAL:
            return keep_goal
        if keep_tool_end and kind in (TOOL_START, TOOL_END):
            return True
        # An unknown kind (a newer file, or a plugin's side-channel) is inert
        # on replay, so carry it verbatim instead of silently deleting another
        # version's data (audit P2).
        return kind not in KNOWN_KINDS

    return keep


#: Model-facing text of a synthesized result for a call the last assistant
#: turn issued but no result ever answered (an interrupted run).
SYNTHESIZED_RESULT_TEXT = (
    "This tool call never completed: the session was interrupted before its "
    "result was recorded. Its outcome is unknown — inspect the current state "
    "before re-issuing the call."
)


async def repair_interrupted_run(
    session: Session, messages: list[Message]
) -> list[Message]:
    """Synthesize unknown-outcome results for dangling tool calls on resume.

    A crash between the assistant's ``message_end`` and its tool results (a
    torn tail, a kill mid tool-run) leaves the transcript's last assistant
    turn holding calls that nothing answers. ``replayable`` would drop them
    from the next request silently; this appends one error result per
    unanswered call instead, so the file, the display and the model all learn
    the outcome is unknown. Only the *last* assistant turn is scanned: the
    append-only flow answers earlier turns before the next one starts, and a
    torn tail can only cut the end.

    Calls of failed/aborted turns keep their ``replayable`` treatment — the
    synthesized results only ever inform the model about healthy ``tool_use``
    turns cut by a crash. No-op (nothing written) when there is no file, no
    assistant message, no calls, or every call is answered.
    """
    if not messages or not session.path.is_file():
        return messages
    last_at = next(
        (
            index
            for index in range(len(messages) - 1, -1, -1)
            if isinstance(messages[index], AssistantMessage)
        ),
        None,
    )
    if last_at is None:
        return messages
    answered = {
        message.tool_call_id
        for message in messages[last_at + 1 :]
        if isinstance(message, ToolResultMessage)
    }
    dangling = [
        block
        for block in messages[last_at].content
        if isinstance(block, ToolCall)
        and not (block.id == "" and block.name == "")
        and block.id not in answered
    ]
    if not dangling:
        return messages
    now = now_ms()
    for call in dangling:  # source order: the transcript must read coherently
        result = ToolResultMessage(
            tool_call_id=call.id,
            tool_name=call.name,
            content=[TextContent(text=SYNTHESIZED_RESULT_TEXT)],
            is_error=True,
            timestamp=now,
        )
        await session.append(result)
        messages.append(result)
    return messages
