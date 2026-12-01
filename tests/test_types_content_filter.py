"""Role-legal content filtering in message_from_json.

Assistant content accepts text/thinking/toolCall (no images); toolResult
content accepts text/image (no thinking/toolCall). Deserialization must drop
blocks that are illegal for the role rather than leaking them past the type.
"""

from zenagent.types import (
    AssistantMessage,
    ToolResultMessage,
    message_from_json,
)


def _kinds(msg) -> set[str]:
    return {type(b).__name__ for b in msg.content}


def test_assistant_message_drops_image_block():
    msg = message_from_json(
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "hi"},
                {"type": "thinking", "thinking": "hmm"},
                {"type": "image", "mime_type": "image/png", "data": "AAAA"},
            ],
            "provider": "x",
            "model": "m",
            "usage": {"input": 1},
            "stop_reason": "stop",
            "timestamp": 0,
        }
    )
    assert isinstance(msg, AssistantMessage)
    kinds = _kinds(msg)
    assert "TextContent" in kinds
    assert "ThinkingContent" in kinds
    assert "ImageContent" not in kinds


def test_tool_result_message_drops_thinking_block():
    msg = message_from_json(
        {
            "role": "toolResult",
            "tool_call_id": "c1",
            "tool_name": "t",
            "content": [
                {"type": "text", "text": "out"},
                {"type": "image", "mime_type": "image/png", "data": "AAAA"},
                {"type": "thinking", "thinking": "x"},
            ],
            "is_error": False,
            "timestamp": 0,
        }
    )
    assert isinstance(msg, ToolResultMessage)
    kinds = _kinds(msg)
    assert "TextContent" in kinds
    assert "ImageContent" in kinds
    assert "ThinkingContent" not in kinds


def test_user_message_drops_role_illegal_blocks():
    from zenagent.types import UserMessage

    msg = message_from_json(
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "look"},
                {"type": "image", "mime_type": "image/png", "data": "AAAA"},
                {"type": "thinking", "thinking": "x"},
                {"type": "toolCall", "id": "c1", "name": "t", "arguments": {}},
            ],
            "timestamp": 0,
        }
    )
    assert isinstance(msg, UserMessage)
    langs = sorted(_kinds(msg))
    assert langs == ["ImageContent", "TextContent"]
