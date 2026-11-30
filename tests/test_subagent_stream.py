"""Live subagent row patches: the contract a watching panel paints from.

One dict per visible change, in arrival order. A change the tracker does not
describe here is a row the panel would only learn from its next full snapshot,
so every branch of :meth:`SubagentTracker.on_event` is pinned.
"""

from __future__ import annotations

from zenagent.agent.protocol import ToolResultAgent
from zenagent.app.subagent_tracker import SubagentTracker
from zenagent.events import AgentEvent, AssistantEvent
from zenagent.types import AssistantMessage, TextContent, Usage, UserMessage


def _assistant(text: str = "", *, thinking: str | None = None) -> AssistantMessage:
    content: list = [TextContent(text=text)] if text else []
    if thinking is not None:
        from zenagent.types import ThinkingContent

        content.append(ThinkingContent(thinking=thinking))
    return AssistantMessage(
        content=content,
        provider="p",
        model="m",
        usage=Usage(),
        stop_reason="stop",
        timestamp=2,
    )


def _delta(kind: str, text: str) -> AgentEvent:
    return AgentEvent(
        type="message_update",
        assistant_event=AssistantEvent(
            type=kind,
            partial=_assistant(""),
            delta=text,
        ),
    )


def _push(tracker: SubagentTracker, event: AgentEvent) -> dict | None:
    return tracker.on_event("c1", "event", {"event": event})


def test_a_child_run_pushes_one_patch_per_visible_change():
    tracker = SubagentTracker(lambda: None)

    assert tracker.on_event("c1", "start", {"name": "R", "model": "m"}) == {
        "op": "reset"
    }

    opened = _push(tracker, AgentEvent(type="message_start", message=UserMessage(content="go", timestamp=1)))
    assert opened is not None
    assert opened["op"] == "append"
    assert opened["view"]["kind"] == "user"
    assert opened["view"]["text"] == "go"

    started = _push(tracker, AgentEvent(type="message_start", message=_assistant("")))
    assert started is not None
    assert started["op"] == "append"
    row_id = started["view"]["id"]

    first = _push(tracker, _delta("text_delta", "he"))
    assert first == {"op": "delta", "id": row_id, "field": "text", "delta": "he"}
    second = _push(tracker, _delta("text_delta", "llo"))
    assert second == {"op": "delta", "id": row_id, "field": "text", "delta": "llo"}

    settled = _push(
        tracker, AgentEvent(type="message_end", message=_assistant("it is in the gateway"))
    )
    assert settled is not None
    assert settled["op"] == "replace"
    assert settled["view"]["text"] == "it is in the gateway"

    card = _push(
        tracker,
        AgentEvent(
            type="tool_execution_start",
            tool_call_id="t1",
            tool_name="bash",
            args={"command": "ls"},
        ),
    )
    assert card is not None
    assert card["op"] == "append"
    assert card["view"]["kind"] == "tool"
    assert card["view"]["name"] == "bash"

    progress = _push(
        tracker,
        AgentEvent(
            type="tool_execution_update",
            tool_call_id="t1",
            partial_result=ToolResultAgent(content=[TextContent(text="line 1")]),
        ),
    )
    assert progress is not None
    assert progress["op"] == "replace"
    assert progress["view"]["progress"] == "line 1"
    # A chatty tool outruns a panel: the second update inside the window is
    # dropped (the settle patch carries the end state).
    assert (
        _push(
            tracker,
            AgentEvent(
                type="tool_execution_update",
                tool_call_id="t1",
                partial_result=ToolResultAgent(content=[TextContent(text="line 2")]),
            ),
        )
        is None
    )

    done = _push(
        tracker,
        AgentEvent(type="tool_execution_end", tool_call_id="t1", is_error=False, duration_ms=5),
    )
    assert done is not None
    assert done["op"] == "replace"
    assert done["view"]["status"] == "ok"

    assert tracker.on_event(
        "c1", "end", {"name": "R", "status": "ok", "duration_ms": 9, "cost": 0.1, "tokens": 7}
    ) == {"op": "end"}


def test_a_delta_without_message_start_opens_the_row():
    """Some providers open the assistant row with the first delta, not start."""
    tracker = SubagentTracker(lambda: None)
    tracker.on_event("c1", "start", {"name": "R", "model": "m"})

    patch = _push(tracker, _delta("text_delta", "hello"))
    assert patch is not None
    assert patch["op"] == "append"
    assert patch["view"]["kind"] == "assistant"
    assert patch["view"]["text"] == "hello"


def test_thinking_deltas_patch_their_own_field():
    tracker = SubagentTracker(lambda: None)
    tracker.on_event("c1", "start", {"name": "R", "model": "m"})
    started = _push(tracker, AgentEvent(type="message_start", message=_assistant("")))

    assert started is not None
    patch = _push(tracker, _delta("thinking_delta", "why"))
    assert patch == {
        "op": "delta",
        "id": started["view"]["id"],
        "field": "thinking",
        "delta": "why",
    }


def test_an_empty_answer_drops_its_row():
    """An aborted turn settles with no text: the panel must not keep a blank row."""
    tracker = SubagentTracker(lambda: None)
    tracker.on_event("c1", "start", {"name": "R", "model": "m"})
    started = _push(tracker, AgentEvent(type="message_start", message=_assistant("")))

    assert started is not None
    dropped = _push(tracker, AgentEvent(type="message_end", message=_assistant("")))
    assert dropped == {"op": "drop", "id": started["view"]["id"]}


def test_a_tool_result_announcement_paints_nothing():
    """Tool results also arrive as `message_start`; they add no row."""
    from zenagent.types import ToolResultMessage

    tracker = SubagentTracker(lambda: None)
    tracker.on_event("c1", "start", {"name": "R", "model": "m"})
    opened = _push(tracker, AgentEvent(type="message_start", message=_assistant("")))
    assert opened is not None

    result = ToolResultMessage(
        tool_call_id="t1",
        tool_name="bash",
        content=[TextContent(text="ok")],
        is_error=False,
        timestamp=3,
    )
    assert _push(tracker, AgentEvent(type="message_start", message=result)) is None


def test_events_that_paint_nothing_push_nothing():
    tracker = SubagentTracker(lambda: None)
    # No transcript for this call id: an event cannot become a patch.
    assert _push(tracker, _delta("text_delta", "x")) is None
    # A tool update for a card the builder never opened.
    assert (
        _push(tracker, AgentEvent(type="tool_execution_update", tool_call_id="ghost"))
        is None
    )
