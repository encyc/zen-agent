"""openai-responses adapter: request mapping and stream assembly."""

import json
from pathlib import Path

import zenagent.providers.openai_responses as resp
from zenagent.providers.catalog import Model
from zenagent.providers.compat import CompatFlags
from zenagent.providers.openai_completions import StreamOptions
from zenagent.providers.transport import iter_sse_data
from zenagent.types import (
    AssistantMessage,
    Cost,
    ImageContent,
    SystemMessage,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolDef,
    ToolResultMessage,
    Usage,
    UserMessage,
)

FIXTURES = Path(__file__).resolve().parent.parent / "zenagent" / "providers" / "fixtures"

WEATHER = ToolDef(
    name="get_weather",
    description="weather",
    parameters={"type": "object", "properties": {"city": {"type": "string"}}},
)


def model(*, supports_vision: bool = False) -> Model:
    return Model(
        id="gpt-test", provider="openai", api="openai-responses",
        base_url="https://api.test/v1", context_window=1000, max_tokens=100,
        reasoning=True, cost=Cost(), compat=CompatFlags(),
        supports_vision=supports_vision,
    )


def test_request_mapping_uses_instructions_and_input_items():
    messages = [
        SystemMessage(content="be brief", timestamp=1),
        UserMessage(content="hi", timestamp=2),
        AssistantMessage(
            content=[TextContent(text="calling"), ToolCall(id="c1", name="get_weather", arguments={"city": "A"})],
            provider="p", model="m", usage=Usage(), stop_reason="tool_use", timestamp=3,
        ),
        ToolResultMessage(tool_call_id="c1", tool_name="get_weather",
                          content=[TextContent(text="sunny")], is_error=False, timestamp=4),
    ]
    url, headers, body = resp.build_params(model(), messages, [WEATHER], StreamOptions(api_key="k", thinking="high"))
    assert url == "https://api.test/v1/responses"
    assert headers["Authorization"] == "Bearer k"
    assert body["instructions"] == "be brief"
    assert body["input"][0] == {"role": "user", "content": [{"type": "input_text", "text": "hi"}]}
    assert body["input"][1]["role"] == "assistant"  # assistant text turn
    assert body["input"][2]["type"] == "function_call" and body["input"][2]["call_id"] == "c1"
    assert body["input"][3] == {"type": "function_call_output", "call_id": "c1", "output": "sunny"}
    assert body["tools"][0]["type"] == "function"
    assert body["reasoning"] == {"effort": "high"}


async def _events(name: str):
    lines = [line + "\n" for line in (FIXTURES / name).read_text().splitlines()]

    async def source():
        for line in lines:
            yield line

    async def chunks():
        async for payload in iter_sse_data(source()):
            yield json.loads(payload)

    return [event async for event in resp._events_from_chunks(model(), chunks())]


async def test_text_fixture_assembles_deltas_and_usage():
    events = await _events("openai-responses-text.txt")
    types = [event.type for event in events]
    assert types[0] == "start" and types[-1] == "done"
    final = events[-1].partial
    assert final.stop_reason == "stop"
    assert final.response_id == "resp_text_1"
    assert final.content[0].text == "Hello from Responses"
    assert final.usage.input == 20 and final.usage.output == 5
    assert final.usage.cache_read == 8


async def test_toolcall_fixture_assembles_arguments():
    events = await _events("openai-responses-toolcall.txt")
    final = events[-1].partial
    assert events[-1].reason == "tool_use"
    call = final.content[0]
    assert isinstance(call, ToolCall)
    assert call.name == "get_weather" and call.arguments == {"city": "Beijing"}
    assert call.arguments_error is None


async def test_incomplete_turn_with_calls_reports_length():
    events = await _events("openai-responses-incomplete-toolcall.txt")
    final = events[-1].partial
    assert events[-1].reason == "length"
    assert final.stop_reason == "length"
    assert isinstance(final.content[0], ToolCall)


async def test_incomplete_event_with_calls_reports_length():
    events = await _events("openai-responses-incomplete-event.txt")
    final = events[-1].partial
    assert events[-1].reason == "length"
    assert final.stop_reason == "length"
    assert isinstance(final.content[0], ToolCall)


def _image_messages() -> list:
    return [
        AssistantMessage(
            content=[ToolCall(id="c1", name="screenshot", arguments={})],
            provider="p", model="m", usage=Usage(), stop_reason="tool_use", timestamp=3,
        ),
        ToolResultMessage(
            tool_call_id="c1",
            tool_name="screenshot",
            content=[
                TextContent(text="viewport"),
                ImageContent(data="aGVsbG8=", mime_type="image/png"),
            ],
            is_error=False,
            timestamp=4,
        ),
    ]


def test_tool_result_images_ride_inside_function_call_output_for_vision_models():
    """Responses carries tool images natively: no synthetic user turn needed."""
    _, _, body = resp.build_params(
        model(supports_vision=True), _image_messages(), [], StreamOptions(api_key="k")
    )
    assert body["input"] == [
        {"type": "function_call", "call_id": "c1", "name": "screenshot", "arguments": "{}"},
        {
            "type": "function_call_output",
            "call_id": "c1",
            "output": [
                {"type": "input_text", "text": "viewport"},
                {
                    "type": "input_image",
                    "detail": "auto",
                    "image_url": "data:image/png;base64,aGVsbG8=",
                },
            ],
        },
    ]


def test_image_only_tool_result_has_no_empty_text_part():
    messages = [
        AssistantMessage(
            content=[ToolCall(id="c1", name="screenshot", arguments={})],
            provider="p", model="m", usage=Usage(), stop_reason="tool_use", timestamp=3,
        ),
        ToolResultMessage(
            tool_call_id="c1",
            tool_name="screenshot",
            content=[ImageContent(data="aGVsbG8=", mime_type="image/png")],
            is_error=False,
            timestamp=4,
        ),
    ]
    _, _, body = resp.build_params(
        model(supports_vision=True), messages, [], StreamOptions(api_key="k")
    )
    output = body["input"][1]["output"]
    assert output == [
        {
            "type": "input_image",
            "detail": "auto",
            "image_url": "data:image/png;base64,aGVsbG8=",
        }
    ]


def test_tool_result_images_become_a_placeholder_without_vision():
    _, _, body = resp.build_params(
        model(), _image_messages(), [], StreamOptions(api_key="k")
    )
    assert body["input"] == [
        {"type": "function_call", "call_id": "c1", "name": "screenshot", "arguments": "{}"},
        {
            "type": "function_call_output",
            "call_id": "c1",
            "output": (
                "viewport\n(tool image omitted: model does not support images)"
            ),
        },
    ]


def test_empty_and_whitespace_tool_output_gets_a_placeholder():
    for text in ("", "\r\n", " \n\t"):
        messages = [
            AssistantMessage(
                content=[ToolCall(id="c1", name="bash", arguments={})],
                provider="p", model="m", usage=Usage(), stop_reason="tool_use", timestamp=3,
            ),
            ToolResultMessage(
                tool_call_id="c1",
                tool_name="bash",
                content=[TextContent(text=text)],
                is_error=False,
                timestamp=4,
            ),
        ]
        _, _, body = resp.build_params(
            model(), messages, [], StreamOptions(api_key="k")
        )
        assert body["input"][1]["output"] == "(no tool output)"


async def _reasoning_events(chunks: list[dict]):
    async def source():
        for chunk in chunks:
            yield chunk

    return [event async for event in resp._events_from_chunks(model(), source())]


async def test_reasoning_items_round_trip_through_the_signature():
    events = await _reasoning_events(
        [
            {"type": "response.created", "response": {"id": "resp_r1"}},
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {"type": "reasoning", "id": "rs_1", "summary": []},
            },
            {
                "type": "response.reasoning_summary_text.delta",
                "output_index": 0,
                "delta": "thinking ",
            },
            {
                "type": "response.reasoning_summary_text.delta",
                "output_index": 0,
                "delta": "hard",
            },
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": {
                    "type": "reasoning",
                    "id": "rs_1",
                    "encrypted_content": "enc-1",
                    "summary": [{"type": "summary_text", "text": "thinking hard"}],
                },
            },
            {"type": "response.output_text.delta", "delta": "answer"},
            {
                "type": "response.completed",
                "response": {"status": "completed", "id": "resp_r1"},
            },
        ]
    )
    types = [event.type for event in events]
    assert types[0] == "start"
    assert types.count("thinking_start") == 1
    assert types.count("thinking_end") == 1
    assert "thinking_delta" in types
    final = events[-1].partial
    block = final.content[0]
    assert isinstance(block, ThinkingContent)
    assert block.thinking == "thinking hard"
    stored = json.loads(block.signature)
    assert stored["id"] == "rs_1" and stored["encrypted_content"] == "enc-1"

    messages = [final, UserMessage(content="next", timestamp=9)]
    _, _, body = resp.build_params(
        model(), messages, [], StreamOptions(api_key="k", thinking="high")
    )
    assert body["include"] == ["reasoning.encrypted_content"]
    assert body["input"][0] == stored


async def test_completed_event_backfills_encrypted_reasoning_content():
    """Azure sends encrypted_content only on response.completed.output."""
    events = await _reasoning_events(
        [
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {"type": "reasoning", "id": "rs_2", "summary": []},
            },
            {
                "type": "response.output_item.done",
                "output_index": 0,
                "item": {
                    "type": "reasoning",
                    "id": "rs_2",
                    "summary": [{"type": "summary_text", "text": "x"}],
                },
            },
            {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "output": [
                        {
                            "type": "reasoning",
                            "id": "rs_2",
                            "encrypted_content": "enc-2",
                        }
                    ],
                },
            },
        ]
    )
    block = events[-1].partial.content[0]
    assert isinstance(block, ThinkingContent)
    assert json.loads(block.signature)["encrypted_content"] == "enc-2"


def test_include_is_only_sent_for_reasoning_effort_requests():
    messages = [UserMessage(content="hi", timestamp=1)]
    _, _, body = resp.build_params(model(), messages, [], StreamOptions(api_key="k"))
    assert "include" not in body
    assert "reasoning" not in body
