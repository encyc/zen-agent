"""Composable request-time context pipeline and overflow pruning.

``ContextPipeline`` is the single home for request-time context budget state
(``context_window``, ``api``, ``last_usage``, ``last_usage_api``) and ordered
pre-prune projection ``stages`` (such as checkpoint/rewind). It deliberately
does not own session persistence, LLM summarization, system prompt assembly, or
provider wire sanitization.

Token sizing delegates to :func:`zenagent.providers.limits.estimate_prompt_tokens`
(CJK wide-character aware, image flat estimate, tool-call arguments) when no
provider ``Usage`` is available, and to
:func:`zenagent.context_budget.projected_occupancy` once a real usage reading
exists.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from zenagent.context_budget import projected_occupancy
from zenagent.providers.limits import estimate_prompt_tokens
from zenagent.types import (
    AssistantMessage,
    Message,
    SystemMessage,
    ToolResultMessage,
    Usage,
    UserMessage,
)

__all__ = [
    "PRUNE_TARGET",
    "PRUNE_TRIGGER",
    "ContextGuard",
    "ContextPipeline",
    "ContextStage",
    "naive_overflow_prune",
    "token_estimate",
]

#: Fraction of the context window that triggers pruning.
PRUNE_TRIGGER: float = 0.85
#: Fraction the pruned transcript is brought back down to.
PRUNE_TARGET: float = 0.70

ContextStage = Callable[[list[Message]], Awaitable[list[Message]] | list[Message]]


def token_estimate(
    messages: list[Message],
    last_usage: Usage | None = None,
    *,
    api: str = "",
) -> int:
    """Best available estimate of how full the context is.

    A real ``usage`` from the provider beats any estimate, so prefer it when the
    caller has one; otherwise fall back to ``estimate_prompt_tokens``.
    """
    if last_usage is not None:
        return projected_occupancy(messages, last_usage, api)
    return estimate_prompt_tokens(messages)


def _split_turns(messages: list[Message]) -> tuple[list[Message], list[list[Message]]]:
    """Split into a leading system block and whole user-initiated turns."""
    leading: list[Message] = []
    index = 0
    while index < len(messages) and isinstance(messages[index], SystemMessage):
        leading.append(messages[index])
        index += 1
    turns: list[list[Message]] = []
    for message in messages[index:]:
        if isinstance(message, UserMessage) or not turns:
            turns.append([message])
        else:
            turns[-1].append(message)
    return leading, turns


def _split_turn_steps(
    turn: list[Message],
) -> tuple[Message | None, list[list[Message]]]:
    """Separate an optional leading UserMessage anchor from atomic steps.

    Each ``AssistantMessage`` is grouped with all contiguous following
    ``ToolResultMessage``s so tool calls and their results are never split. Any
    other message forms a 1-item step.
    """
    if turn and isinstance(turn[0], UserMessage):
        anchor: Message | None = turn[0]
        rest = turn[1:]
    else:
        anchor = None
        rest = turn

    steps: list[list[Message]] = []
    for message in rest:
        if isinstance(message, AssistantMessage):
            steps.append([message])
        elif (
            isinstance(message, ToolResultMessage)
            and steps
            and isinstance(steps[-1][0], AssistantMessage)
        ):
            steps[-1].append(message)
        else:
            steps.append([message])
    return anchor, steps


async def naive_overflow_prune(
    messages: list[Message],
    context_window: int,
    last_usage: Usage | None = None,
    *,
    api: str = "",
) -> list[Message]:
    """Drop the oldest whole turns when the request would overflow the window.

    Never drops the leading system message or the newest turn; a turn that
    requested tools is dropped together with its tool results, so no
    ``tool_call`` is left without a result. When only a single turn remains and
    it still overflows, drop the oldest atomic steps inside that turn while
    preserving its anchor ``UserMessage`` and newest step.
    """
    if context_window <= 0 or not messages:
        return messages

    used = token_estimate(messages, last_usage, api=api)
    if used <= context_window * PRUNE_TRIGGER:
        return messages

    target = context_window * PRUNE_TARGET
    leading, turns = _split_turns(messages)
    remaining = used
    while len(turns) > 1 and remaining > target:
        dropped = turns.pop(0)
        remaining -= estimate_prompt_tokens(dropped)

    if len(turns) == 1 and remaining > target:
        anchor, steps = _split_turn_steps(turns[0])
        while len(steps) > 1 and remaining > target:
            dropped = steps.pop(0)
            remaining -= estimate_prompt_tokens(dropped)
        rebuilt: list[Message] = []
        if anchor is not None:
            rebuilt.append(anchor)
        for step in steps:
            rebuilt.extend(step)
        turns = [rebuilt]

    pruned = [*leading, *(message for turn in turns for message in turn)]
    return pruned if len(pruned) < len(messages) else messages


@dataclass
class ContextPipeline:
    """Request-time context budget tracker and ordered pre-prune stage runner."""

    context_window: int
    last_usage: Usage | None = None
    api: str = ""
    last_usage_api: str = ""
    stages: list[ContextStage] = field(default_factory=list)

    def on_event(self, event: Any) -> None:
        """Remember the last real usage (subscribe this to Agent events)."""
        event_type = getattr(event, "type", None)
        if event_type == "message_end" and isinstance(
            getattr(event, "message", None), AssistantMessage
        ):
            self.last_usage = event.message.usage
            self.last_usage_api = self.api
        elif event_type == "context_compacted":
            self.reset_usage()

    def set_model(self, context_window: int, api: str = "") -> None:
        """Update active model window and dialect, preserving last usage dialect."""
        self.context_window = context_window
        self.api = api

    def reset_usage(self) -> None:
        """Clear cached usage so the next request re-sizes from the transcript."""
        self.last_usage = None
        self.last_usage_api = ""

    def sync_transcript(
        self,
        messages: Sequence[Message],
        *,
        resolve_api: Callable[[AssistantMessage], str] | None = None,
    ) -> None:
        """Reseed budget state from the newest assistant message in ``messages``."""
        for message in reversed(messages):
            if isinstance(message, AssistantMessage):
                self.last_usage = message.usage
                self.last_usage_api = (
                    resolve_api(message) if resolve_api is not None else self.api
                )
                return
        self.reset_usage()

    def effective_usage_api(self, fallback: str = "") -> str:
        """Wire dialect for ``last_usage``, falling back to ``fallback`` then ``api``."""
        return self.last_usage_api or fallback or self.api

    def occupancy(self, messages: Sequence[Message] = ()) -> int:
        """Projected token occupancy using last usage plus trailing messages."""
        return projected_occupancy(
            list(messages), self.last_usage, self.effective_usage_api()
        )

    async def transform(self, messages: list[Message]) -> list[Message]:
        """Run all registered stages in order, then apply overflow pruning.

        When a stage shrinks the request (fewer messages or smaller estimated
        tokens), stale ``last_usage`` from before the stage is ignored for this
        pruning decision so the shrunk view is re-measured honestly.
        """
        current = list(messages)
        if not self.stages:
            return await naive_overflow_prune(
                current,
                self.context_window,
                self.last_usage,
                api=self.effective_usage_api(),
            )
        for stage in self.stages:
            result = stage(current)
            if inspect.isawaitable(result):
                current = list(await result)
            else:
                current = list(result)
        prune_usage = self.last_usage
        if prune_usage is not None and (
            len(current) < len(messages)
            or estimate_prompt_tokens(current) < estimate_prompt_tokens(messages)
        ):
            prune_usage = None
        return await naive_overflow_prune(
            current,
            self.context_window,
            prune_usage,
            api=self.effective_usage_api(),
        )


#: Backwards-compatible alias for callers referring to ``ContextGuard``.
ContextGuard = ContextPipeline
