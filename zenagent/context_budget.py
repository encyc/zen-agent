"""Provider-aware token occupancy for every context budget consumer.

The provider's ``Usage`` is the only source of truth for what the next request
carries: OpenAI/Gemini report a prompt total including cached tokens, while
Anthropic reports the uncached input and separate cache buckets.  Tool results
appended after the assistant that produced the usage have not been counted yet,
so they are projected with the full (unclipped) prompt estimator.
"""

from __future__ import annotations

from zenagent.providers.limits import estimate_prompt_tokens
from zenagent.types import AssistantMessage, Message, Usage

__all__ = ["context_occupancy", "projected_occupancy"]


def context_occupancy(usage: Usage, api: str) -> int:
    """Tokens the next request carries, sized by the last request's usage.

    ``Usage.input`` is the prompt total on OpenAI-style and Gemini dialects
    (cached tokens included), but the uncached remainder on Anthropic, where
    the cache buckets are reported separately. The assistant's output joins
    the transcript too, so it counts as occupancy. One request only: earlier
    turns are already inside that prompt, and adding them counts the session.
    """
    prompt = usage.input
    if api == "anthropic-messages":
        prompt += usage.cache_read + usage.cache_write
    return prompt + usage.output


def _trailing_message_tokens(messages: list[Message]) -> int:
    """Tokens appended after the assistant whose request reported the usage."""
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], AssistantMessage):
            trailing = messages[index + 1 :]
            return estimate_prompt_tokens(trailing) if trailing else 0
    return 0


def projected_occupancy(
    messages: list[Message], usage: Usage | None, api: str = ""
) -> int:
    """Current context estimate: last usage plus messages not in that usage.

    An empty ``api`` keeps the historical ``input + cache_read`` wording for
    callers that predate provider-aware sizing; production callers pass the
    active model's api.
    """
    if usage is None:
        return 0
    used = (
        context_occupancy(usage, api)
        if api
        else usage.input + usage.cache_read
    )
    return used + _trailing_message_tokens(messages)
