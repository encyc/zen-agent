"""Tests for the neutral provider-aware context budget helpers."""

from zenagent.context_budget import context_occupancy, projected_occupancy
from zenagent.providers.limits import estimate_prompt_tokens
from zenagent.types import (
    AssistantMessage,
    TextContent,
    Usage,
    UserMessage,
)


def test_provider_cache_semantics():
    usage = Usage(input=40, cache_read=45, cache_write=10, output=5)
    assert context_occupancy(usage, "anthropic-messages") == 100
    assert context_occupancy(usage, "openai-completions") == 45


def test_projected_occupancy_includes_full_trailing_messages():
    usage = Usage(input=500, output=0)
    messages = [
        UserMessage(content="go", timestamp=1),
        AssistantMessage(
            content=[TextContent(text="ok")],
            provider="test",
            model="m",
            usage=Usage(),
            stop_reason="stop",
            timestamp=2,
        ),
        UserMessage(content="x" * 5000, timestamp=3),
    ]
    projected = projected_occupancy(messages, usage, "openai-completions")
    assert projected == 500 + estimate_prompt_tokens(messages[-1:])
    assert projected >= 850


def test_projected_occupancy_keeps_legacy_empty_api_semantics():
    usage = Usage(input=40, cache_read=45, output=5)
    messages = [UserMessage(content="after", timestamp=1)]
    assert projected_occupancy(messages, usage) == 40 + 45
