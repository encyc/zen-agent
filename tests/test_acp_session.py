"""AcpSession: prompt turns, tool updates, approvals, cancel, and modes."""

import asyncio

import pytest
from conftest import scripted_stream

from zenagent.app.agent_profile import AgentProfile
from zenagent.app.bootstrap import prepare
from zenagent.app.runtime import RuntimeOptions
from zenagent.cli.acp.session import AcpSession
from zenagent.events import AssistantEvent
from zenagent.types import AssistantMessage, TextContent, Usage


class FakeConnection:
    def __init__(self, permission: str = "allow_once") -> None:
        self.frames: list[dict] = []
        self.permission = permission

    def notify(self, method: str, params: dict) -> None:
        self.frames.append({"method": method, "params": params})

    async def request(self, method: str, params: dict) -> dict:
        self.frames.append({"method": method, "params": params})
        return {"outcome": {"outcome": "selected", "optionId": self.permission}}

    @property
    def updates(self) -> list[dict]:
        return [
            frame["params"]["update"]
            for frame in self.frames
            if frame["method"] == "session/update"
        ]


def hanging_stream():
    """Yield one delta, then wait for the abort token and report aborted."""

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="waiting")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        yield AssistantEvent(
            type="text_delta", partial=partial, content_index=0, delta="waiting"
        )
        while options.abort is not None and not options.abort.aborted:
            await asyncio.sleep(0.01)
        partial.stop_reason = "aborted"
        yield AssistantEvent(type="error", partial=partial, reason="aborted")

    return stream


def terminal_only_stream():
    """Text only in the terminal message: no delta before done."""

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="whole answer")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="stop",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


@pytest.fixture
async def make_session(app_env, tmp_path):
    created: list[AcpSession] = []

    async def make(turns, permission: str = "allow_once"):
        prepared = await prepare(
            RuntimeOptions(
                root=tmp_path,
                mode="ask",
                profile=AgentProfile(mcp=False, skills=False, templates=False),
            ),
            stream_fn=scripted_stream(*turns),
            allow_missing_key=True,
        )
        connection = FakeConnection(permission)
        session = AcpSession("s1", tmp_path, prepared, connection)
        created.append(session)
        return session

    yield make
    for session in created:
        await session.close()


async def test_prompt_streams_text_and_stops(make_session):
    session = await make_session([[("text", "hello"), ("end", "stop")]])
    result = await session.prompt("hi")
    assert result == {"stopReason": "end_turn"}
    updates = session.connection.updates
    assert any(update["sessionUpdate"] == "agent_message_chunk" for update in updates)
    assert updates[-1]["sessionUpdate"] == "agent_message_chunk"


async def test_tool_call_permission_and_result(make_session, tmp_path):
    session = await make_session(
        [
            [
                (
                    "tool",
                    ("call-1", "write_file", {"path": "a.txt", "content": "hi"}),
                ),
                ("end", "tool_use"),
            ],
            [("text", "done"), ("end", "stop")],
        ]
    )
    result = await session.prompt("write it")
    assert result == {"stopReason": "end_turn"}
    assert (tmp_path / "a.txt").read_text() == "hi"
    methods = [frame["method"] for frame in session.connection.frames]
    assert "session/request_permission" in methods
    tool_updates = [
        update
        for update in session.connection.updates
        if update["sessionUpdate"] in ("tool_call", "tool_call_update")
    ]
    assert tool_updates
    assert {update["toolCallId"] for update in tool_updates} == {"call-1"}


async def test_cancel_returns_cancelled(make_session):
    session = await make_session([])
    prepared = session.prepared
    prepared.runtime.agent.stream_fn = hanging_stream()
    task = asyncio.create_task(session.prompt("wait"))
    await asyncio.sleep(0.1)
    session.cancel()
    assert await task == {"stopReason": "cancelled"}


async def test_second_prompt_waits(make_session):
    session = await make_session(
        [
            [("text", "one"), ("end", "stop")],
            [("text", "two"), ("end", "stop")],
        ]
    )
    first = asyncio.create_task(session.prompt("1"))
    second = asyncio.create_task(session.prompt("2"))
    assert await first == {"stopReason": "end_turn"}
    assert await second == {"stopReason": "end_turn"}


async def test_prompt_after_close_is_refused(make_session):
    session = await make_session([[("text", "ok"), ("end", "stop")]])
    await session.close()
    with pytest.raises(Exception) as info:
        await session.prompt("hi")
    assert "closed" in str(info.value)


async def test_cancel_while_idle_does_not_poison_the_next_prompt(make_session):
    session = await make_session([[("text", "ok"), ("end", "stop")]])
    session.cancel()
    assert await session.prompt("hi") == {"stopReason": "end_turn"}


async def test_set_mode_updates_runtime_and_notifies(make_session):
    session = await make_session([[("text", "ok"), ("end", "stop")]])
    session.set_mode("plan")
    assert session.runtime.mode == "plan"
    assert any(
        update["sessionUpdate"] == "current_mode_update"
        for update in session.connection.updates
    )


async def test_terminal_only_text_is_still_emitted(make_session):
    session = await make_session([])
    session.prepared.runtime.agent.stream_fn = terminal_only_stream()
    assert await session.prompt("hi") == {"stopReason": "end_turn"}
    chunks = [
        update["content"]["text"]
        for update in session.connection.updates
        if update["sessionUpdate"] == "agent_message_chunk"
    ]
    assert "".join(chunks) == "whole answer"
