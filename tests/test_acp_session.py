"""AcpSession: prompt turns, tool updates, approvals, cancel, and modes."""

import asyncio

import pytest
from conftest import scripted_stream

from zenagent.acp.jsonrpc import RpcError
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.cli.acp.session import AcpSession
from zenagent.events import AssistantEvent
from zenagent.types import AssistantMessage, TextContent, Usage


class FakeConnection:
    def __init__(self, permission: str = "allow_once") -> None:
        self.frames: list[dict] = []
        self.permission = permission
        self.cancel_scopes: list[str | None] = []

    def notify(self, method: str, params: dict) -> None:
        self.frames.append({"method": method, "params": params})

    def cancel_pending(self, *, scope: str | None = None) -> None:
        self.cancel_scopes.append(scope)

    async def request(self, method: str, params: dict, **kwargs) -> dict:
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
    assert session.connection.cancel_scopes == [session.session_id]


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


def failing_stream():
    """A provider that rejects the request with a 402, like an empty balance."""

    async def stream(model, messages, tools, options):
        raise RuntimeError(
            "Client error '402 Payment Required' for url "
            "'https://api.deepseek.com/chat/completions': Insufficient Balance"
        )
        yield  # pragma: no cover - unreachable, keeps this an async generator

    return stream


async def test_failed_run_tells_the_reader_why(make_session):
    """A provider failure must reach the client, not just stderr.

    Before this, a 402 or a timeout arrived as ``stopReason: "refusal"`` with
    no text at all, and the client printed "the model refused on content-policy
    grounds" — leaving the actual reason (which ``ChatController`` had already
    classified into an actionable line) on stderr where no client looks.
    """
    session = await make_session([])
    session.prepared.runtime.agent.stream_fn = failing_stream()
    result = await session.prompt("hi")

    # ACP defines no error stop reason; the turn simply ends, and the reason
    # travels as message text. "refusal" would misreport it as a policy stop.
    assert result == {"stopReason": "end_turn"}
    text = "".join(
        update["content"]["text"]
        for update in session.connection.updates
        if update["sessionUpdate"] == "agent_message_chunk"
    )
    assert "insufficient balance" in text.lower()


# -- config options: model / thinking / mode -------------------------------


def _option(options: list[dict], config_id: str) -> dict:
    for option in options:
        if option["id"] == config_id:
            return option
    raise AssertionError(f"no config option {config_id!r} in {[o['id'] for o in options]}")


async def test_config_options_are_select_shaped(make_session):
    """Zed only puts Select options in its toolbar, keyed by category."""
    session = await make_session([[("text", "ok"), ("end", "stop")]])
    options = session.config_options()
    for option in options:
        assert option["type"] == "select", option
        assert option["currentValue"] in {row["value"] for row in option["options"]}
    model = _option(options, "model")
    assert model["category"] == "model"
    # The value must be provider/model-id: zen refuses a bare id outright.
    assert all("/" in row["value"] for row in model["options"])
    # mode is offered as a config option too, not only as the legacy modes field.
    assert _option(options, "mode")["category"] == "mode"


async def test_thinking_option_follows_the_model(make_session):
    session = await make_session([[("text", "ok"), ("end", "stop")]])
    reasoning = session.runtime.agent.model.reasoning
    ids = [option["id"] for option in session.config_options()]
    assert ("thinking" in ids) is reasoning


async def test_set_config_option_thinking_updates_the_agent(make_session):
    session = await make_session([[("text", "ok"), ("end", "stop")]])
    if not session.runtime.agent.model.reasoning:
        pytest.skip("model cannot think")
    session.set_config_option("thinking", "low")
    assert session.runtime.agent.thinking == "low"
    session.set_config_option("thinking", "off")
    assert session.runtime.agent.thinking is None
    assert any(
        update["sessionUpdate"] == "config_option_update"
        for update in session.connection.updates
    )


async def test_set_config_option_rejects_unknown_ids_and_bad_values(make_session):
    session = await make_session([[("text", "ok"), ("end", "stop")]])
    with pytest.raises(RpcError):
        session.set_config_option("nope", "x")
    with pytest.raises(RpcError):
        session.set_config_option("thinking", "telepathic")


async def test_set_config_option_mode_switches_runtime(make_session):
    session = await make_session([[("text", "ok"), ("end", "stop")]])
    options = session.set_config_option("mode", "plan")
    assert session.runtime.mode == "plan"
    assert _option(options, "mode")["currentValue"] == "plan"
    kinds = [u["sessionUpdate"] for u in session.connection.updates]
    assert "config_option_update" in kinds
    assert "current_mode_update" in kinds


async def test_set_mode_emits_both_mode_and_config_option_updates(make_session):
    session = await make_session([[("text", "ok"), ("end", "stop")]])
    session.set_mode("auto")
    kinds = [u["sessionUpdate"] for u in session.connection.updates]
    assert "current_mode_update" in kinds
    assert "config_option_update" in kinds


async def test_loop_detected_emits_detail_and_end_turn(make_session):
    from zenagent.events import AgentEvent

    session = await make_session([[("text", "ok"), ("end", "stop")]])
    session._on_event(
        AgentEvent(
            type="agent_end",
            termination="loop_detected",
            detail="repeated bash error 5 times",
        )
    )
    session._flush_run_failure("loop_detected")
    chunks = [
        u["content"]["text"]
        for u in session.connection.updates
        if u["sessionUpdate"] == "agent_message_chunk"
    ]
    assert any("repeated bash error 5 times" in c for c in chunks)


async def test_retry_attempt_emits_thought_notice(make_session):
    from zenagent.events import AgentEvent, RetryAttempt
    from zenagent.types import AssistantMessage, Usage

    session = await make_session([[("text", "ok"), ("end", "stop")]])
    msg = AssistantMessage(
        content=[],
        provider="p",
        model="m",
        usage=Usage(),
        stop_reason="error",
        error_message="429 rate limit",
        timestamp=0,
    )
    session._on_event(
        AgentEvent(
            type="retry_attempt",
            retry=RetryAttempt(attempt=1, max_retries=3, delay_s=1.5, message=msg),
        )
    )
    thoughts = [
        u["content"]["text"]
        for u in session.connection.updates
        if u["sessionUpdate"] == "agent_thought_chunk"
    ]
    assert any("1/3" in text and "429 rate limit" in text for text in thoughts)
