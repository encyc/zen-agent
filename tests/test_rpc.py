"""JSONL RPC server: protocol, results, error handling, shutdown."""

import asyncio
import json

from zenagent.agent import Agent
from zenagent.cli.rpc import RpcServer
from zenagent.events import AssistantEvent
from zenagent.providers.catalog import Model
from zenagent.providers.compat import CompatFlags
from zenagent.types import AssistantMessage, Cost, TextContent, Usage


def model() -> Model:
    return Model(
        id="m", provider="p", api="openai-completions", base_url="https://x/v1",
        context_window=1000, max_tokens=100, reasoning=False, cost=Cost(),
        compat=CompatFlags(),
    )


def stream(text="hello"):
    async def fn(model_, messages, tools, options):
        partial = AssistantMessage(
            content=[], provider="p", model="m", usage=Usage(),
            stop_reason="pending", timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        block = TextContent(text="")
        partial.content.append(block)
        for chunk in (text, " world"):
            block.text += chunk
            yield AssistantEvent(type="text_delta", partial=partial, content_index=0, delta=chunk)
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return fn


def make_agent(text="hello") -> Agent:
    return Agent(model=model(), system_prompt="s", api_key="k", stream_fn=stream(text))


def drive(lines: list[str]):
    queue = list(lines)
    writes: list[str] = []

    async def read_line() -> str | None:
        await asyncio.sleep(0)
        return queue.pop(0) if queue else None

    def write_line(text: str) -> None:
        writes.append(text)

    return queue, writes, read_line, write_line


async def run(lines: list[str], agent: Agent | None = None):
    _queue, writes, read_line, write_line = drive(lines)
    server = RpcServer(agent or make_agent(), read_line, write_line)
    code = await server.run()
    return code, [json.loads(line) for line in writes]


async def test_prompt_streams_events_and_returns_a_result():
    code, messages = await run([
        json.dumps({"type": "prompt", "id": "1", "text": "hi"}),
        json.dumps({"type": "shutdown", "id": "9"}),
    ])
    assert code == 0
    types = [message["type"] for message in messages]
    assert "event" in types
    result = next(m for m in messages if m["type"] == "result" and m.get("id") == "1")
    assert result["ok"] is True
    assert result["text"] == "hello world"
    assert result["termination"] == "stop"
    assert result["usage"]["output"] == 0
    # every line is JSON (already parsed) and carries a type
    assert all("type" in message for message in messages)


async def test_status_reports_model_and_message_count():
    _, messages = await run([
        json.dumps({"type": "status", "id": "s"}),
        json.dumps({"type": "shutdown", "id": "9"}),
    ])
    status = next(m for m in messages if m.get("id") == "s")
    assert status["model"] == "m" and status["running"] is False
    # The qualified ref is the client's model identity (prefs replay).
    assert status["model_ref"] == "p/m"


async def test_bad_json_is_reported_and_the_server_keeps_going():
    _, messages = await run([
        "{not json",
        json.dumps({"type": "status", "id": "s"}),
        json.dumps({"type": "shutdown", "id": "9"}),
    ])
    assert messages[0]["type"] == "error" and "bad request" in messages[0]["message"]
    assert any(m.get("id") == "s" for m in messages)


async def test_unknown_type_and_missing_prompt_text_are_errors():
    _, messages = await run([
        json.dumps({"type": "nope", "id": "x"}),
        json.dumps({"type": "prompt", "id": "y", "text": "  "}),
        json.dumps({"type": "shutdown", "id": "9"}),
    ])
    errors = [m for m in messages if m["type"] == "error"]
    assert any("unknown type" in e["message"] for e in errors)
    assert any("needs text" in e["message"] for e in errors)


async def test_cancel_when_idle_is_a_noop():
    _, messages = await run([
        json.dumps({"type": "cancel", "id": "c"}),
        json.dumps({"type": "shutdown", "id": "9"}),
    ])
    cancelled = next(m for m in messages if m.get("id") == "c")
    assert cancelled["cancelled"] is False


async def test_eof_ends_the_loop():
    code, messages = await run([])
    assert code == 0
    assert messages == []


def test_serialize_event_carries_bounded_partial_tool_output():
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.cli.rpc import serialize_event
    from zenagent.events import AgentEvent

    partial = ToolResultAgent(content=[TextContent(text="x" * 10_000)])
    payload = serialize_event(
        AgentEvent(
            type="tool_execution_update", tool_name="bash", partial_result=partial
        )
    )
    assert payload["type"] == "tool_execution_update"
    assert payload["tool_name"] == "bash"
    assert len(payload["partial_result"]) == 4000

    # a plain event stays unchanged: no stray key
    assert "partial_result" not in serialize_event(AgentEvent(type="turn_start"))


def test_serialize_event_names_the_images_of_a_user_message():
    """An image-only turn (a pasted screenshot with no caption) must not paint
    an empty user row: the live projection says `[image <mime>]`, exactly what
    the transcript snapshot says."""
    from zenagent.cli.rpc import serialize_event
    from zenagent.events import AgentEvent
    from zenagent.types import ImageContent, UserMessage

    image_only = UserMessage(
        content=[ImageContent(data="aGk=", mime_type="image/png")], timestamp=1
    )
    payload = serialize_event(
        AgentEvent(type="message_start", message=image_only)
    )
    assert payload["message"]["role"] == "user"
    assert payload["message"]["text"] == "[image image/png]"

    captioned = UserMessage(
        content=[
            ImageContent(data="aGk=", mime_type="image/png"),
            TextContent(text="看这张图"),
        ],
        timestamp=2,
    )
    payload = serialize_event(
        AgentEvent(type="message_start", message=captioned)
    )
    assert payload["message"]["text"] == "[image image/png]\n看这张图"


def test_serialize_event_carries_the_end_reason_and_its_detail():
    from zenagent.cli.rpc import serialize_event
    from zenagent.events import AgentEvent

    end = serialize_event(
        AgentEvent(
            type="agent_end",
            termination="loop_detected",
            detail='5x echo({"x": 1})',
        )
    )
    assert end["termination"] == "loop_detected"
    assert end["detail"] == '5x echo({"x": 1})'

    # A normal finish has no detail to explain: the key stays off the wire.
    plain = serialize_event(AgentEvent(type="agent_end", termination="stop"))
    assert plain["termination"] == "stop"
    assert "detail" not in plain


def test_serialize_event_carries_tool_args_result_and_duration():
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.cli.rpc import serialize_event
    from zenagent.events import AgentEvent

    start = serialize_event(
        AgentEvent(
            type="tool_execution_start",
            tool_name="bash",
            tool_call_id="c1",
            args={"command": "echo hi"},
        )
    )
    assert json.loads(start["args"]) == {"command": "echo hi"}

    end = serialize_event(
        AgentEvent(
            type="tool_execution_end",
            tool_name="bash",
            tool_call_id="c1",
            is_error=False,
            duration_ms=12,
            result=ToolResultAgent(content=[TextContent(text="hi there")]),
        )
    )
    assert end["duration_ms"] == 12
    assert end["result_text"] == "hi there"


def test_serialize_event_bounds_tool_args_and_results():
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.cli.rpc import serialize_event
    from zenagent.events import AgentEvent

    start = serialize_event(
        AgentEvent(
            type="tool_execution_start",
            tool_name="bash",
            args={"command": "x" * 10_000},
        )
    )
    assert len(start["args"]) == 4000

    end = serialize_event(
        AgentEvent(
            type="tool_execution_end",
            tool_name="bash",
            result=ToolResultAgent(content=[TextContent(text="y" * 10_000)]),
        )
    )
    assert len(end["result_text"]) == 4000


def test_serialize_event_carries_tool_stats_on_agent_end():
    from zenagent.cli.rpc import serialize_event
    from zenagent.events import AgentEvent

    payload = serialize_event(
        AgentEvent(type="agent_end", tool_stats={"tools": {"bash": {"calls": 1}}})
    )
    assert payload["tool_stats"] == {"tools": {"bash": {"calls": 1}}}


def test_serialize_event_carries_a_retry_attempt():
    from zenagent.cli.rpc import serialize_event
    from zenagent.events import AgentEvent, RetryAttempt
    from zenagent.types import AssistantMessage, Usage

    failed = AssistantMessage(
        content=[], provider="p", model="m", usage=Usage(), stop_reason="error",
        timestamp=0, error_message="connection reset",
    )
    payload = serialize_event(
        AgentEvent(
            type="retry_attempt",
            retry=RetryAttempt(attempt=2, max_retries=3, delay_s=1.0, message=failed),
        )
    )
    assert payload["type"] == "retry_attempt"
    assert payload["attempt"] == 2
    assert payload["max_retries"] == 3
    assert payload["delay_ms"] == 1000
    assert payload["model"] == "m"
    assert payload["error"] == "connection reset"
    assert serialize_event(AgentEvent(type="turn_start")).get("attempt") is None
