"""Google Generative AI (``generateContent``) adapter.

Request side: ``contents`` with user/model roles, ``systemInstruction`` and
``functionDeclarations``. Stream side: SSE chunks carrying candidate parts;
``functionCall`` parts arrive complete, so a tool call is emitted in one step.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator

import httpx

from zenagent.clock import now_ms
from zenagent.events import AbortToken, AssistantEvent
from zenagent.providers.catalog import Model
from zenagent.providers.history import (
    downgrade_unsupported_images,
    replayable,
    tool_image_caption,
)
from zenagent.providers.limits import fit_stream_options
from zenagent.providers.stream_options import StreamOptions
from zenagent.providers.transport import (
    get_shared_async_client,
    iter_sse_data,
    post_stream,
)
from zenagent.types import (
    AssistantMessage,
    ImageContent,
    Message,
    StopReason,
    SystemMessage,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolDef,
    ToolResultMessage,
    Usage,
    UserMessage,
)

__all__ = ["build_request", "stream", "to_contents"]

_STOP_REASONS = {"STOP": "stop", "MAX_TOKENS": "length"}


def _image_part(block: ImageContent) -> dict:
    """One Gemini inline image part."""
    return {"inlineData": {"mimeType": block.mime_type, "data": block.data}}


def _user_parts(content) -> list[dict]:
    if isinstance(content, str):
        return [{"text": content}]
    parts: list[dict] = []
    for block in content:
        if isinstance(block, TextContent):
            parts.append({"text": block.text})
        elif isinstance(block, ImageContent):
            parts.append(_image_part(block))
    return parts


_GEMINI_VERSION = re.compile(r"^gemini(?:-live)?-(\d+)")


def _supports_multimodal_function_response(model_id: str) -> bool:
    """Whether images may be nested inside ``functionResponse.parts``.

    Gemini 3+ accepts multimodal function responses; Gemini 2.x and older need
    the image in a separate user turn. Mirrors pi-ai's rule, including its
    default for ids that do not name a Gemini version.
    """
    match = _GEMINI_VERSION.match(model_id.lower())
    if match is None:
        return True
    return int(match.group(1)) >= 3


#: A Gemini thought signature is base64 (standard or URL-safe); anything else is
#: foreign metadata (or corrupt) and is not sent back.
_BASE64_SIGNATURE = re.compile(r"^[A-Za-z0-9+/_-]+={0,2}$")


def _thought_signature(signature: object, *, same_model: bool) -> str | None:
    if not same_model or not isinstance(signature, str) or not signature:
        return None
    if len(signature) % 4 != 0 or not _BASE64_SIGNATURE.match(signature):
        return None
    return signature


def _assistant_parts(message: AssistantMessage, model: Model) -> list[dict]:
    """Model history blocks → Gemini parts.

    A thinking block replays as a ``thought: true`` part carrying its
    ``thoughtSignature`` only when it came from this same provider and model
    (pi-ai's rule); another model's thinking is sent as plain text, unsigned.
    """
    same_model = message.provider == model.provider and message.model == model.id
    parts: list[dict] = []
    for block in message.content:
        if isinstance(block, TextContent):
            if block.text:
                parts.append({"text": block.text})
        elif isinstance(block, ThinkingContent):
            signature = _thought_signature(block.signature, same_model=same_model)
            if not block.thinking.strip() and signature is None:
                continue
            if signature is not None:
                parts.append(
                    {
                        "thought": True,
                        "text": block.thinking,
                        "thoughtSignature": signature,
                    }
                )
            else:
                parts.append({"text": block.thinking})
        elif isinstance(block, ToolCall):
            parts.append(
                {
                    "functionCall": {
                        "name": block.name,
                        "args": {} if block.arguments_error else block.arguments,
                    }
                }
            )
    return parts


class _GoogleThinking:
    """``thought: true`` parts of one stream → a single ThinkingContent.

    The signature can arrive on any part of a thought block and only on the
    first delta sometimes (pi-ai's ``retainThoughtSignature``); the last
    non-empty value is kept.
    """

    __slots__ = ("block", "open")

    def __init__(self) -> None:
        self.block: ThinkingContent | None = None
        self.open = False

    def feed(self, part: dict, partial: AssistantMessage) -> list[AssistantEvent]:
        if part.get("thought") is not True:
            return []
        events: list[AssistantEvent] = []
        if self.block is None:
            self.block = ThinkingContent(thinking="")
            partial.content.append(self.block)
            self.open = True
            events.append(
                AssistantEvent(
                    type="thinking_start",
                    partial=partial,
                    content_index=partial.content.index(self.block),
                )
            )
        signature = part.get("thoughtSignature")
        if isinstance(signature, str) and signature:
            self.block.signature = signature
        text = part.get("text")
        if isinstance(text, str) and text:
            self.block.thinking += text
            events.append(
                AssistantEvent(
                    type="thinking_delta",
                    partial=partial,
                    content_index=partial.content.index(self.block),
                    delta=text,
                )
            )
        return events

    def close(self, partial: AssistantMessage) -> list[AssistantEvent]:
        if not self.open or self.block is None:
            return []
        self.open = False
        return [
            AssistantEvent(
                type="thinking_end",
                partial=partial,
                content_index=partial.content.index(self.block),
                content=self.block.thinking,
            )
        ]


def _append_text(partial: AssistantMessage, text: object) -> list[AssistantEvent]:
    if not isinstance(text, str) or not text:
        return []
    events: list[AssistantEvent] = []
    block = next((b for b in partial.content if isinstance(b, TextContent)), None)
    if block is None:
        block = TextContent(text="")
        partial.content.append(block)
        events.append(
            AssistantEvent(
                type="text_start", partial=partial, content_index=len(partial.content) - 1
            )
        )
    block.text += text
    events.append(
        AssistantEvent(
            type="text_delta",
            partial=partial,
            content_index=partial.content.index(block),
            delta=text,
        )
    )
    return events


def _part_events(partial: AssistantMessage, part: dict) -> list[AssistantEvent]:
    if part.get("thought") is True:
        return []
    events = _append_text(partial, part.get("text"))
    function_call = part.get("functionCall")
    if not isinstance(function_call, dict):
        return events
    call = ToolCall(
        id=f"call_{len(partial.content)}",
        name=str(function_call.get("name") or ""),
        arguments=function_call.get("args") or {},
    )
    partial.content.append(call)
    index = len(partial.content) - 1
    events.append(
        AssistantEvent(
            type="toolcall_start", partial=partial, content_index=index, tool_call=call
        )
    )
    events.append(
        AssistantEvent(
            type="toolcall_end", partial=partial, content_index=index, tool_call=call
        )
    )
    return events


def to_contents(messages: list[Message], model: Model) -> tuple[str, list[dict]]:
    """Split the transcript into a system instruction and ``contents`` turns.

    A tool result becomes a ``functionResponse`` (``output`` for success,
    ``error`` for a failed call). A vision model's images ride inside
    ``functionResponse.parts`` on Gemini 3+, and in a separate user turn on
    older models, which reject the multimodal form. An empty result names the
    attached image or sends an empty string, never a whitespace-only payload
    some endpoints reject.
    """
    messages = downgrade_unsupported_images(
        messages, supports_vision=model.supports_vision
    )
    multimodal = _supports_multimodal_function_response(model.id)
    system_parts: list[str] = []
    contents: list[dict] = []

    def push(role: str, parts: list[dict]) -> None:
        if not parts:
            return
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": role, "parts": parts})

    def append_function_response(part: dict) -> None:
        # Cloud Code Assist wants all function responses of a turn in one
        # user content; only merge into a user turn that is one.
        last = contents[-1] if contents else None
        if (
            last is not None
            and last["role"] == "user"
            and any("functionResponse" in item for item in last["parts"])
        ):
            last["parts"].append(part)
        else:
            contents.append({"role": "user", "parts": [part]})

    for message in messages:
        if isinstance(message, SystemMessage):
            system_parts.append(message.content)
        elif isinstance(message, UserMessage):
            push("user", _user_parts(message.content))
        elif isinstance(message, AssistantMessage):
            push("model", _assistant_parts(message, model))
        elif isinstance(message, ToolResultMessage):
            text = "\n".join(
                b.text for b in message.content if isinstance(b, TextContent)
            )
            images = [b for b in message.content if isinstance(b, ImageContent)]
            response_value = (
                text if text.strip() else ("(see attached image)" if images else "")
            )
            function_response: dict = {
                "name": message.tool_name,
                "response": {
                    "error" if message.is_error else "output": response_value
                },
            }
            if images and multimodal:
                function_response["parts"] = [
                    _image_part(block) for block in images
                ]
            append_function_response({"functionResponse": function_response})
            if images and not multimodal:
                contents.append(
                    {
                        "role": "user",
                        "parts": [
                            {
                                "text": tool_image_caption(
                                    message.tool_name,
                                    message.tool_call_id,
                                    len(images),
                                )
                            },
                            *(_image_part(block) for block in images),
                        ],
                    }
                )
    return "\n\n".join(part for part in system_parts if part), contents


def build_request(
    model: Model, messages: list[Message], tools: list[ToolDef], options: StreamOptions
) -> tuple[str, dict, dict]:
    options = fit_stream_options(model, messages, options, tools)
    system, contents = to_contents(messages, model)
    body: dict = {"contents": contents}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if tools:
        body["tools"] = [
            {"functionDeclarations": [*(
                {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                }
                for tool in tools
            )]}
        ]
    generation: dict = {"maxOutputTokens": options.max_tokens or model.max_tokens}
    if options.temperature is not None:
        generation["temperature"] = options.temperature
    body["generationConfig"] = generation
    headers = {"x-goog-api-key": options.api_key, "content-type": "application/json"}
    if options.extra_headers:
        headers.update(options.extra_headers)
    url = f"{model.base_url.rstrip('/')}/models/{model.id}:streamGenerateContent?alt=sse"
    return url, headers, body


async def _events_from_chunks(
    model: Model, chunks: AsyncIterator[dict], abort: AbortToken | None = None
) -> AsyncIterator[AssistantEvent]:
    partial = AssistantMessage(
        content=[],
        provider=model.provider,
        model=model.id,
        usage=Usage(),
        stop_reason="pending",
        timestamp=now_ms(),
    )
    yield AssistantEvent(type="start", partial=partial)

    stop_reason: StopReason | None = None
    error_message: str | None = None
    thinking = _GoogleThinking()

    async for chunk in chunks:
        if abort is not None and abort.aborted:
            partial.stop_reason = "aborted"
            yield AssistantEvent(type="error", partial=partial, reason="aborted")
            return
        if not isinstance(chunk, dict):
            continue
        prompt_feedback = chunk.get("promptFeedback") or {}
        if prompt_feedback.get("blockReason"):
            partial.stop_reason = "error"
            partial.error_message = f"blocked: {prompt_feedback['blockReason']}"
            yield AssistantEvent(type="error", partial=partial, reason="error")
            return
        usage = chunk.get("usageMetadata") or {}
        if usage:
            partial.usage.input = usage.get("promptTokenCount", partial.usage.input) or 0
            partial.usage.output = usage.get("candidatesTokenCount", partial.usage.output) or 0
            partial.usage.cache_read = usage.get("cachedContentTokenCount", 0) or 0
        for candidate in chunk.get("candidates") or []:
            content = candidate.get("content") or {}
            for part in content.get("parts") or []:
                if not isinstance(part, dict):
                    continue
                for event in thinking.feed(part, partial) + _part_events(partial, part):
                    yield event
            reason = candidate.get("finishReason")
            if isinstance(reason, str) and reason:
                mapped = _STOP_REASONS.get(reason)
                if mapped is not None:
                    if stop_reason is None:
                        stop_reason = mapped
                else:
                    stop_reason = "error"
                    error_message = f"provider stopped with finishReason {reason!r}"

    for event in thinking.close(partial):
        yield event
    has_calls = any(isinstance(block, ToolCall) for block in partial.content)
    if stop_reason is None:
        stop_reason = "error"
        error_message = "stream ended without finishReason"
    # ``length`` must survive: the loop refuses to execute a truncated call
    # (contracts §5), so only a provider-declared stop may become ``tool_use``.
    if stop_reason == "stop" and has_calls:
        partial.stop_reason = "tool_use"
    else:
        partial.stop_reason = stop_reason
    if error_message is not None:
        partial.error_message = error_message
    yield AssistantEvent(
        type="done" if partial.stop_reason != "error" else "error",
        partial=partial,
        reason=partial.stop_reason,
    )


async def _chunk_stream(response: httpx.Response) -> AsyncIterator[dict]:
    async def lines() -> AsyncIterator[str]:
        async for line in response.aiter_lines():
            yield f"{line}\n"

    async for payload in iter_sse_data(lines()):
        try:
            yield json.loads(payload)
        except ValueError:
            continue


async def stream(
    model: Model, messages: list[Message], tools: list[ToolDef], options: StreamOptions
) -> AsyncIterator[AssistantEvent]:
    messages = replayable(messages)
    url, headers, body = build_request(model, messages, tools, options)
    client = get_shared_async_client()
    response = await post_stream(client, url, headers, body, abort=options.abort)
    try:
        async for event in _events_from_chunks(
            model, _chunk_stream(response), options.abort
        ):
            yield event
    finally:
        await response.aclose()
