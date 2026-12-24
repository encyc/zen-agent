"""Tests for the stream side of the OpenAI-compatible adapter.

SSE fixture files under ``zenagent/providers/fixtures`` (one complete
``data:`` JSON chunk per line, exactly what the wire carries, terminated by
``data: [DONE]``) are replayed through ``iter_sse_data`` into an async
generator of parsed chunk dicts and fed to ``_events_from_chunks`` — the
pure chunk→event assembly core. No HTTP is involved except the final wiring
test, which drives the public ``stream()`` through ``httpx.MockTransport``.
"""

import json
from pathlib import Path

import httpx
import pytest

import zenagent.providers.openai_completions as oc
from zenagent.events import AbortToken
from zenagent.providers.catalog import Model
from zenagent.providers.compat import CompatFlags
from zenagent.providers.openai_completions import (
    StreamOptions,
    _events_from_chunks,
    stream,
)
from zenagent.providers.transport import iter_sse_data
from zenagent.types import (
    AssistantMessage,
    Cost,
    ImageContent,
    SystemMessage,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)

FIXTURES = Path(__file__).resolve().parent.parent / "zenagent" / "providers" / "fixtures"

# Mirrors the catalog's zai dialect (see zenagent/catalog.yaml: zai-coding-cn).
ZAI = CompatFlags(
    thinking_format="zai",
    zai_tool_stream=True,
    supports_developer_role=False,
    supports_reasoning_effort=True,
)


def _model(base_url: str = "https://api.test/v1") -> Model:
    return Model(
        id="glm-5.3",
        provider="zai-coding-cn",
        api="openai-completions",
        base_url=base_url,
        context_window=1000000,
        max_tokens=131072,
        reasoning=True,
        cost=Cost(input=1.0, output=2.0),
        compat=ZAI,
    )


async def _fixture_chunks(name: str):
    """Replay a fixture file as an async generator of parsed chunk dicts.

    Lines (blank SSE separators included) go through ``iter_sse_data``
    exactly as ``_chunk_stream`` frames a live response, so the replay
    exercises the real dispatch and ``[DONE]`` handling.
    """
    lines = [
        line + "\n"
        for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines()
    ]

    async def source():
        for line in lines:
            yield line

    async for payload in iter_sse_data(source()):
        yield json.loads(payload)


async def _replay(name: str) -> list:
    model = _model()
    return [event async for event in _events_from_chunks(model, _fixture_chunks(name))]


async def _inline(chunks: list[dict]) -> list:
    """Feed hand-written chunk dicts straight into the assembly core."""

    async def source():
        for chunk in chunks:
            yield chunk

    return [event async for event in _events_from_chunks(_model(), source())]


def _of_type(events: list, type_: str) -> list:
    return [event for event in events if event.type == type_]


# ------------------------------------------------- scenario 1: text + thinking


async def test_text_plus_thinking_event_sequence_and_usage():
    events = await _replay("zai-glm-5.3-text+thinking.txt")
    assert [event.type for event in events] == [
        "start",
        "thinking_start",
        "thinking_delta",
        "thinking_delta",
        "thinking_end",
        "text_start",
        "text_delta",
        "text_delta",
        "text_end",
        "done",
    ]
    # One partial instance, mutated in place, carried by every event.
    assert all(event.partial is events[0].partial for event in events)
    partial = events[0].partial
    assert partial.provider == "zai-coding-cn"
    assert partial.model == "glm-5.3"
    assert partial.response_id == "chatcmpl-zai-0001"

    thinking_deltas = _of_type(events, "thinking_delta")
    assert [event.delta for event in thinking_deltas] == [
        "The user asks about the ",
        "weather in Tokyo.",
    ]
    thinking_end = _of_type(events, "thinking_end")[0]
    assert thinking_end.content == "The user asks about the weather in Tokyo."

    thinking = partial.content[0]
    assert isinstance(thinking, ThinkingContent)
    assert thinking.thinking == "The user asks about the weather in Tokyo."
    assert thinking.signature == "reasoning_content"  # field it arrived on

    text_start = _of_type(events, "text_start")[0]
    assert text_start.content_index == 1  # thinking precedes text
    text = partial.content[1]
    assert isinstance(text, TextContent)
    assert text.text == "Tokyo in March is mild, around 8-15C."

    done = events[-1]
    assert done.type == "done" and done.reason == "stop"
    assert partial.stop_reason == "stop"
    assert partial.usage.input == 24
    assert partial.usage.output == 18
    assert partial.usage.reasoning == 6
    assert partial.usage.cost.total == pytest.approx(
        24 * 1.0 / 1_000_000 + 18 * 2.0 / 1_000_000
    )
    assert partial.duration_ms is None  # the loop sets duration, not the adapter


# ------------------------------------------------------ scenario 2: tool call


async def test_toolcall_incremental_assembly():
    events = await _replay("zai-glm-5.3-toolcall.txt")
    assert [event.type for event in events] == [
        "start",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_delta",
        "toolcall_end",
        "done",
    ]
    toolcall_start = _of_type(events, "toolcall_start")[0]
    assert toolcall_start.tool_call.id == "call_zai_001"
    assert toolcall_start.tool_call.name == "get_weather"
    assert toolcall_start.content_index == 0

    deltas = _of_type(events, "toolcall_delta")
    assert [event.delta for event in deltas] == ['{"city": ', '"Tokyo", "unit": "celsius"}']

    toolcall_end = _of_type(events, "toolcall_end")[0]
    assert toolcall_end.tool_call.arguments == {"city": "Tokyo", "unit": "celsius"}
    assert toolcall_end.tool_call.arguments_error is None
    assert toolcall_end.tool_call is events[-1].partial.content[0]

    done = events[-1]
    assert done.type == "done" and done.reason == "tool_use"
    assert done.partial.stop_reason == "tool_use"
    assert done.partial.usage.output == 15


# -------------------------------------------------- scenario 3: bad JSON args


async def test_badjson_arguments_degrade_and_stream_still_done():
    events = await _replay("badjson-toolcall.txt")
    assert events[-1].type == "done"  # degradation does not fail the stream
    assert events[-1].reason == "tool_use"

    call = _of_type(events, "toolcall_end")[0].tool_call
    assert call.arguments == {}
    assert call.arguments_error == 'invalid JSON arguments: {"city": Tokyo}'
    assert events[-1].partial.content[0].arguments == {}


# ------------------------------------------- scenario 4: parallel multi-tool


async def test_multi_tool_interleaved_indexes():
    events = await _replay("multi-tool-parallel.txt")
    assert [event.type for event in events] == [
        "start",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_delta",
        "toolcall_delta",
        "toolcall_end",
        "toolcall_end",
        "done",
    ]
    starts = _of_type(events, "toolcall_start")
    assert [event.tool_call.name for event in starts] == ["read_file", "bash"]

    # Interleaved argument fragments route to the right block.
    deltas = _of_type(events, "toolcall_delta")
    assert [event.tool_call.name for event in deltas] == [
        "read_file",
        "bash",
        "read_file",
        "bash",
    ]
    assert [event.delta for event in deltas] == [
        '{"pa',
        '{"cm',
        'th": "a.txt"}',
        'd": "ls"}',
    ]

    ends = _of_type(events, "toolcall_end")
    assert [event.tool_call.name for event in ends] == ["read_file", "bash"]
    assert ends[0].tool_call.arguments == {"path": "a.txt"}
    assert ends[1].tool_call.arguments == {"cmd": "ls"}

    partial = events[-1].partial
    assert [type(block).__name__ for block in partial.content] == ["ToolCall", "ToolCall"]
    assert [block.name for block in partial.content] == ["read_file", "bash"]
    assert events[-1].reason == "tool_use"


# ------------------------------------------- scenario 5: deepseek `reasoning`


async def test_deepseek_reasoning_field_and_separate_usage_chunk():
    events = await _replay("deepseek-reasoner.txt")
    assert [event.type for event in events] == [
        "start",
        "thinking_start",
        "thinking_delta",
        "thinking_delta",
        "thinking_end",
        "text_start",
        "text_delta",
        "text_end",
        "done",
    ]
    partial = events[-1].partial
    thinking = partial.content[0]
    assert isinstance(thinking, ThinkingContent)
    assert thinking.thinking == "Let me think about the prime factorization of 84."
    assert thinking.signature == "reasoning"  # the field this fixture used
    assert partial.content[1].text == "84 = 2^2 * 3 * 7"

    assert events[-1].reason == "stop"
    # Usage arrived in a final chunk with empty choices (include_usage style).
    assert partial.usage.output == 24
    assert partial.usage.cache_read == 4
    assert partial.usage.reasoning == 14


# ---------------------------------------------------- scenario 6: mid-abort


async def test_abort_mid_stream_emits_error_and_stops():
    token = AbortToken()

    async def chunks():
        pulled = 0
        async for chunk in _fixture_chunks("zai-glm-5.3-text+thinking.txt"):
            yield chunk
            pulled += 1
            if pulled == 3:
                token.abort()  # fires while the parser pulls the next chunk

    events = [event async for event in _events_from_chunks(_model(), chunks(), token)]
    assert [event.type for event in events] == [
        "start",
        "thinking_start",
        "thinking_delta",
        "thinking_delta",
        "error",
    ]
    error = events[-1]
    assert error.reason == "aborted"
    assert error.partial.stop_reason == "aborted"
    assert "done" not in [event.type for event in events]  # nothing after abort


# ------------------------------- extras: reasoning dedupe / finish mapping


async def test_reasoning_fields_dedupe_first_nonempty_wins():
    chunks = [
        {
            "choices": [
                {
                    "index": 0,
                    # A server echoing the same text into both fields at
                    # once must produce exactly one thinking delta.
                    "delta": {"reasoning_content": "abc", "reasoning": "abc"},
                    "finish_reason": None,
                }
            ]
        },
        {"choices": [{"index": 0, "delta": {"reasoning": "def"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    events = await _inline(chunks)
    deltas = _of_type(events, "thinking_delta")
    assert [event.delta for event in deltas] == ["abc", "def"]
    thinking = events[-1].partial.content[0]
    assert thinking.thinking == "abcdef"
    assert thinking.signature == "reasoning"  # last fragment's field name


async def test_unknown_finish_reason_maps_to_error_event():
    chunks = [
        {"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "content_filter"}]},
    ]
    events = await _inline(chunks)
    last = events[-1]
    assert last.type == "error" and last.reason == "error"
    assert "content_filter" in last.partial.error_message
    assert last.partial.stop_reason == "error"
    assert _of_type(events, "text_end")  # blocks still close before terminal


# ---------------------------------------- extras: tool index fallback to id


async def test_tool_index_fallback_to_id():
    chunks = [
        {
            "choices": [
                {
                    "index": 0,
                    # No chunk-level tool index anywhere: routing by id.
                    "delta": {
                        "tool_calls": [
                            {
                                "id": "call_noi",
                                "type": "function",
                                "function": {
                                    "name": "get_weather",
                                    "arguments": '{"ci',
                                },
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "id": "call_noi",
                                "function": {"arguments": 'ty": "SF"}'},
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
    ]
    events = await _inline(chunks)
    assert len(_of_type(events, "toolcall_start")) == 1
    assert len(_of_type(events, "toolcall_delta")) == 2
    call = _of_type(events, "toolcall_end")[0].tool_call
    assert call.id == "call_noi"
    assert call.arguments == {"city": "SF"}
    assert events[-1].reason == "tool_use"


# ------------------------------------- wiring: public stream() end to end


async def test_stream_wiring_via_mock_transport(monkeypatch):
    fixture = (FIXTURES / "zai-glm-5.3-text+thinking.txt").read_text(encoding="utf-8")
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["json"] = json.loads(request.content)
        return httpx.Response(200, content=fixture.encode())

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(oc, "get_shared_async_client", lambda: client)

    model = _model(base_url="https://api.zai.test/v1/")  # trailing slash
    messages = [
        SystemMessage(content="You are a coding agent.", timestamp=1),
        UserMessage(content="tokyo weather?", timestamp=2),
    ]
    options = StreamOptions(
        api_key="sk-test",
        session_id="sess-42",
        extra_headers={"x-custom": "yes"},
    )
    events = [event async for event in stream(model, messages, [], options)]

    assert captured["url"] == "https://api.zai.test/v1/chat/completions"
    headers = captured["headers"]
    assert headers["authorization"] == "Bearer sk-test"
    assert headers["accept"] == "text/event-stream"
    assert headers["content-type"] == "application/json"
    assert headers["x-opencode-session"] == "sess-42"
    assert headers["x-custom"] == "yes"

    body = captured["json"]
    assert body["model"] == "glm-5.3"
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert body["thinking"] == {"type": "disabled"}
    assert body["messages"] == [
        {"role": "system", "content": "You are a coding agent."},
        {"role": "user", "content": "tokyo weather?"},
    ]
    assert "tools" not in body

    assert events[-1].type == "done"
    assert events[-1].partial.usage.output == 18
    assert events[-1].partial.stop_reason == "stop"


async def test_stream_drops_turns_no_provider_accepts(monkeypatch):
    """Failed/aborted turns kept for the UI must not reach the wire.

    An aborted thinking-only turn serializes to ``content: null`` without
    tool_calls, which strict endpoints reject with a 400 that then poisons
    every later request; the request view drops it instead.
    """
    fixture = (FIXTURES / "zai-glm-5.3-text+thinking.txt").read_text(encoding="utf-8")
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["json"] = json.loads(request.content)
        return httpx.Response(200, content=fixture.encode())

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(oc, "get_shared_async_client", lambda: client)

    def assistant(content, stop_reason, error_message=None):
        return AssistantMessage(
            content=content,
            provider="zai-coding-cn",
            model="glm-5.3",
            usage=Usage(),
            stop_reason=stop_reason,
            timestamp=3,
            error_message=error_message,
        )

    messages = [
        SystemMessage(content="sys", timestamp=0),
        UserMessage(content="first", timestamp=1),
        assistant([ThinkingContent(thinking="partial")], "aborted"),
        UserMessage(content="second", timestamp=4),
        assistant([], "error", error_message="HTTPStatusError: 400 Bad Request"),
        UserMessage(content="third", timestamp=5),
    ]
    events = [
        event
        async for event in stream(
            _model(), messages, [], StreamOptions(api_key="sk-test")
        )
    ]

    assert events[-1].type == "done"
    assert captured["json"]["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "first"},
        {"role": "user", "content": "second"},
        {"role": "user", "content": "third"},
    ]


async def test_stream_moves_tool_result_images_for_a_vision_model(monkeypatch):
    """``stream`` must pass the model's vision flag into the wire projection.

    ``role: "tool"`` carries a string only, so a screenshot from an MCP tool
    would otherwise vanish between the adapter and the model.
    """
    fixture = (FIXTURES / "zai-glm-5.3-text+thinking.txt").read_text(encoding="utf-8")
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["json"] = json.loads(request.content)
        return httpx.Response(200, content=fixture.encode())

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(oc, "get_shared_async_client", lambda: client)

    model = Model(
        id="deepseek-flash",
        provider="deepseek",
        api="openai-completions",
        base_url="https://api.deepseek.test/v1",
        context_window=1_000_000,
        max_tokens=100,
        reasoning=True,
        cost=Cost(),
        compat=CompatFlags(thinking_format="deepseek"),
        supports_vision=True,
    )
    messages = [
        UserMessage(content="what does the page look like?", timestamp=1),
        AssistantMessage(
            content=[ToolCall(id="call_1", name="screenshot", arguments={})],
            provider="deepseek",
            model="deepseek-flash",
            usage=Usage(),
            stop_reason="tool_use",
            timestamp=2,
        ),
        ToolResultMessage(
            tool_call_id="call_1",
            tool_name="screenshot",
            content=[
                TextContent(text="viewport 160x120"),
                ImageContent(data="aGVsbG8=", mime_type="image/png"),
            ],
            is_error=False,
            timestamp=3,
        ),
    ]
    events = [
        event
        async for event in stream(
            model, messages, [], StreamOptions(api_key="sk-test")
        )
    ]

    assert events[-1].type == "done"
    assert captured["json"]["messages"] == [
        {"role": "user", "content": "what does the page look like?"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "screenshot", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "viewport 160x120"},
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "Image returned by tool screenshot (call call_1):",
                },
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,aGVsbG8="},
                },
            ],
        },
    ]


# ---------------------------------------------------------------------------
# Live captures (scripts/capture_sse.py): real wire data beats hand-written
# fixtures. Skipped when the capture is absent (offline checkout).
# ---------------------------------------------------------------------------

DEEPSEEK = CompatFlags(
    thinking_format="deepseek",
    requires_reasoning_content_on_assistant=True,
    supports_developer_role=False,
)


def _deepseek_model(model_id: str = "deepseek-reasoner") -> Model:
    return Model(
        id=model_id,
        provider="deepseek",
        api="openai-completions",
        base_url="https://api.deepseek.com",
        context_window=128000,
        max_tokens=8192,
        reasoning=True,
        cost=Cost(input=0.55, output=2.19),
        compat=DEEPSEEK,
    )


async def _replay_live(name: str, model: Model | None = None) -> list:
    chunks = _fixture_chunks(name)
    return [
        event
        async for event in _events_from_chunks(model or _deepseek_model(), chunks)
    ]


async def test_live_deepseek_reasoning_capture_assembles_thinking_then_text():
    name = "deepseek-reasoner-live-thinking.txt"
    if not (FIXTURES / name).is_file():
        pytest.skip(f"live capture missing: {name}")
    events = await _replay_live(name, _deepseek_model())

    types = [event.type for event in events]
    assert types[0] == "start"
    assert types[-1] == "done"
    assert "thinking_start" in types and "thinking_delta" in types and "thinking_end" in types
    assert "text_start" in types and "text_delta" in types
    # thinking must precede text in the assembled content
    thinking_at = types.index("thinking_start")
    text_at = types.index("text_start")
    assert thinking_at < text_at

    final = events[-1].partial
    assert final.stop_reason == "stop"
    assert final.response_id  # captured from the wire
    assert final.usage.input > 0 and final.usage.output > 0
    assert final.usage.reasoning is not None
    thinking = final.content[0]
    assert isinstance(thinking, ThinkingContent) and thinking.thinking
    assert any(isinstance(block, TextContent) and block.text for block in final.content)


async def test_live_deepseek_toolcall_capture_assembles_arguments():
    name = "deepseek-chat-live-toolcall.txt"
    if not (FIXTURES / name).is_file():
        pytest.skip(f"live capture missing: {name}")
    events = await _replay_live(name, _deepseek_model("deepseek-chat"))

    assert events[-1].type == "done"
    assert events[-1].reason == "tool_use"
    types = [event.type for event in events]
    assert "toolcall_start" in types and "toolcall_end" in types

    from zenagent.types import ToolCall

    calls = [block for block in events[-1].partial.content if isinstance(block, ToolCall)]
    assert len(calls) == 1
    assert calls[0].name == "get_weather"
    assert calls[0].arguments.get("city")
    assert calls[0].arguments_error is None


async def test_live_deepseek_text_capture_is_a_clean_text_turn():
    name = "deepseek-chat-live-text.txt"
    if not (FIXTURES / name).is_file():
        pytest.skip(f"live capture missing: {name}")
    events = await _replay_live(name, _deepseek_model("deepseek-chat"))

    assert events[-1].type == "done"
    assert events[-1].reason == "stop"
    final = events[-1].partial
    assert any(isinstance(block, TextContent) and block.text for block in final.content)
    assert not any(isinstance(block, ThinkingContent) for block in final.content)


# --------------------------------- empty-key pre-flight: bearer_auth


async def test_an_empty_key_fails_before_any_request(monkeypatch):
    """The old ``Bearer `` header died inside httpx as an ``Illegal header
    value`` the user cannot act on; the pre-flight raises the typed error and
    the transport is never touched."""
    requested: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request)
        return httpx.Response(200, content=b"data: [DONE]\n\n")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(oc, "get_shared_async_client", lambda: client)

    from zenagent.providers.stream_options import MissingApiKeyError

    with pytest.raises(MissingApiKeyError, match="no API key"):
        await oc.post_stream(
            client,
            "https://api.test/v1/chat/completions",
            {"Authorization": oc.bearer_auth(_model(), StreamOptions(api_key=""))},
            {},
        )
    assert requested == []


def test_bearer_auth_passes_a_real_key_through():
    assert oc.bearer_auth(_model(), StreamOptions(api_key="sk-test")) == "Bearer sk-test"


def test_a_caller_supplied_authorization_header_bypasses_the_empty_key_check():
    """SDK embedders routing through their own gateway may set Authorization in
    extra_headers; the pre-flight only guards the header this module composes.

    The bypass composes an EMPTY header value (legal in h11) rather than
    "Bearer " (illegal): the adapters' merge is case-sensitive, so a gateway
    header spelled `authorization` would otherwise survive the merge and
    reproduce the original `Illegal header value` crash."""
    from zenagent.providers.stream_options import bearer_auth

    exact = StreamOptions(api_key="", extra_headers={"Authorization": "Bearer gw"})
    headers = {"Authorization": bearer_auth(_model(), exact)}
    headers.update(exact.extra_headers)
    assert headers["Authorization"] == "Bearer gw"

    variant = StreamOptions(api_key="", extra_headers={"authorization": "Bearer gw"})
    assert bearer_auth(_model(), variant) == ""


async def test_missing_finish_reason_is_an_error_not_a_stop():
    events = await _inline([
        {"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]}
    ])
    last = events[-1]
    assert last.type == "error" and last.reason == "error"
    assert last.partial.stop_reason == "error"
    assert "finish_reason" in last.partial.error_message


async def test_top_level_error_chunk_ends_as_error():
    events = await _inline([
        {"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]},
        {"error": {"message": "upstream overloaded", "type": "server_error"}},
    ])
    last = events[-1]
    assert last.type == "error" and last.reason == "error"
    assert last.partial.stop_reason == "error"
    assert "overloaded" in last.partial.error_message


async def test_top_level_string_error_chunk_ends_as_error():
    events = await _inline([{"error": "upstream down"}])
    last = events[-1]
    assert last.type == "error" and last.reason == "error"
    assert "upstream down" in last.partial.error_message


async def test_reasoning_details_replay_signature_round_trips():
    events = await _inline(
        [
            {"choices": [{"delta": {"reasoning_details": [
                {"type": "reasoning.text", "index": 0, "id": "r1", "text": "Think "}
            ]}}]},
            {"choices": [{"delta": {"reasoning_details": [
                {"type": "reasoning.text", "index": 0, "text": "more"}
            ]}}]},
            {"choices": [{"delta": {"content": "answer"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ]
    )
    final = events[-1].partial
    block = final.content[0]
    assert isinstance(block, ThinkingContent)
    details = json.loads(block.signature)
    assert details == [
        {"type": "reasoning.text", "index": 0, "id": "r1", "text": "Think more"}
    ]
    message = oc.to_request_messages([final], CompatFlags(), supports_vision=False)[0]
    assert message["reasoning_details"] == details
    assert "reasoning_content" not in message


async def test_reasoning_opaque_replay_signature_round_trips():
    events = await _inline(
        [
            {"choices": [{"delta": {"reasoning": "plan ", "reasoning_opaque": "opq-1"}}]},
            {"choices": [{"delta": {"reasoning": "more"}}]},
            {"choices": [{"delta": {"content": "ok"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ]
    )
    final = events[-1].partial
    block = final.content[0]
    assert isinstance(block, ThinkingContent)
    assert block.thinking == "plan more"
    assert json.loads(block.signature) == {
        "reasoning_opaque": "opq-1",
        "field": "reasoning",
    }
    message = oc.to_request_messages([final], CompatFlags(), supports_vision=False)[0]
    assert message["reasoning_opaque"] == "opq-1"


async def test_opencode_go_reasoning_field_is_normalized_to_reasoning_content():
    model = Model(
        id="deepseek-v4.1-flash", provider="opencode-go", api="openai-completions",
        base_url="https://opencode.ai/inference/go/v1", context_window=1000000,
        max_tokens=393216, reasoning=True, cost=Cost(), compat=CompatFlags(),
    )

    async def source():
        yield {"choices": [{"delta": {"reasoning": "hmm"}}]}
        yield {"choices": [{"delta": {"content": "ok"}}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

    events = [event async for event in _events_from_chunks(model, source())]
    block = events[-1].partial.content[0]
    assert isinstance(block, ThinkingContent)
    assert block.signature == "reasoning_content"
