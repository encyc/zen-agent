"""OpenAI Responses API adapter (third wire dialect behind StreamFn).

Request side: ``instructions`` carries the system prompt and ``input`` is a list
of items (messages plus function_call / function_call_output entries).
Stream side: ``response.*`` SSE events are folded into the unified event stream.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx

from zenagent.clock import now_ms
from zenagent.events import AbortToken, AssistantEvent
from zenagent.providers.catalog import Model
from zenagent.providers.history import (
    EMPTY_TOOL_OUTPUT,
    downgrade_unsupported_images,
    replayable,
)
from zenagent.providers.limits import fit_stream_options
from zenagent.providers.stream_options import StreamOptions, bearer_auth
from zenagent.providers.transport import (
    get_shared_async_client,
    iter_sse_data,
    post_stream,
)
from zenagent.types import (
    AssistantMessage,
    ImageContent,
    Message,
    SystemMessage,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolDef,
    ToolResultMessage,
    Usage,
    UserMessage,
)

__all__ = ["build_params", "stream", "to_responses_input"]

_REASONING_EFFORTS = {"low", "medium", "high"}


def _user_parts(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "input_text", "text": content}]
    parts: list[dict] = []
    for block in content:
        if isinstance(block, TextContent):
            parts.append({"type": "input_text", "text": block.text})
        elif isinstance(block, ImageContent):
            parts.append(
                {
                    "type": "input_image",
                    "image_url": f"data:{block.mime_type};base64,{block.data}",
                }
            )
    return parts


def to_responses_input(
    messages: list[Message], *, supports_vision: bool
) -> tuple[str, list[dict]]:
    """Split the transcript into ``instructions`` plus Responses input items.

    A ``function_call_output`` whose output is an array of input content can
    carry images natively, so a vision model's tool images stay attached to
    the call (no synthetic user turn). A text-only model gets the image
    replaced by a placeholder, and an empty result says ``(no tool output)``.
    """
    messages = downgrade_unsupported_images(
        messages, supports_vision=supports_vision
    )
    instructions: list[str] = []
    items: list[dict] = []
    for message in messages:
        if isinstance(message, SystemMessage):
            instructions.append(message.content)
        elif isinstance(message, UserMessage):
            items.append({"role": "user", "content": _user_parts(message.content)})
        elif isinstance(message, AssistantMessage):
            items.extend(
                item
                for block in message.content
                if isinstance(block, ThinkingContent)
                for item in [_replay_reasoning_item(block.signature)]
                if item is not None
            )
            texts = [b.text for b in message.content if isinstance(b, TextContent) if b.text]
            if texts:
                items.append(
                    {
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "\n".join(texts)}],
                    }
                )
            for block in message.content:
                if isinstance(block, ToolCall):
                    items.append(
                        {
                            "type": "function_call",
                            "call_id": block.id,
                            "name": block.name,
                            "arguments": json.dumps(
                                block.arguments if not block.arguments_error else {}
                            ),
                        }
                    )
        elif isinstance(message, ToolResultMessage):
            text = "\n".join(
                b.text for b in message.content if isinstance(b, TextContent)
            )
            images = [b for b in message.content if isinstance(b, ImageContent)]
            output: str | list[dict]
            if images:
                output = []
                if text.strip():
                    output.append({"type": "input_text", "text": text})
                output.extend(
                    {
                        "type": "input_image",
                        "detail": "auto",
                        "image_url": (
                            f"data:{block.mime_type};base64,{block.data}"
                        ),
                    }
                    for block in images
                )
            else:
                output = text if text.strip() else EMPTY_TOOL_OUTPUT
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": message.tool_call_id,
                    "output": output,
                }
            )
    return "\n\n".join(part for part in instructions if part), items


def _replay_reasoning_item(signature: str | None) -> dict | None:
    """The original ``reasoning`` output item stored in a thinking signature."""
    if not signature or not signature.startswith("{"):
        return None
    try:
        item = json.loads(signature)
    except ValueError:
        return None
    if not isinstance(item, dict) or item.get("type") != "reasoning":
        return None
    return item


class _ResponsesReasoning:
    """Thinking blocks of one Responses stream (``reasoning`` output items).

    ``signature`` is the JSON of the original reasoning item (id, summary,
    ``encrypted_content``) so :func:`to_responses_input` can put it back in
    the next request — pi-ai's round-trip.
    """

    def __init__(self) -> None:
        self.by_index: dict[int, ThinkingContent] = {}
        self.by_id: dict[str, ThinkingContent] = {}

    def handle(self, kind: str, chunk: dict, partial: AssistantMessage) -> list[AssistantEvent]:
        if kind == "response.output_item.added":
            return self._added(chunk, partial)
        if kind == "response.output_item.done":
            self._done(chunk, partial)
            return []
        if kind == "response.reasoning_summary_part.done":
            return self._text(partial, chunk, "\n\n")
        if kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            return self._text(partial, chunk, None)
        return []

    def _added(self, chunk: dict, partial: AssistantMessage) -> list[AssistantEvent]:
        item = chunk.get("item") or {}
        if item.get("type") != "reasoning":
            return []
        block = ThinkingContent(thinking="")
        partial.content.append(block)
        index = chunk.get("output_index")
        if isinstance(index, int):
            self.by_index[index] = block
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id:
            self.by_id[item_id] = block
        return [
            AssistantEvent(
                type="thinking_start",
                partial=partial,
                content_index=partial.content.index(block),
            )
        ]

    def _block(self, chunk: dict) -> ThinkingContent | None:
        index = chunk.get("output_index")
        return self.by_index.get(index) if isinstance(index, int) else None

    def _text(
        self, partial: AssistantMessage, chunk: dict, joiner: str | None
    ) -> list[AssistantEvent]:
        block = self._block(chunk)
        if block is None:
            return []
        delta = joiner if joiner is not None else chunk.get("delta")
        if not isinstance(delta, str) or not delta:
            return []
        block.thinking += delta
        return [
            AssistantEvent(
                type="thinking_delta",
                partial=partial,
                content_index=partial.content.index(block),
                delta=delta,
            )
        ]

    def _done(self, chunk: dict, partial: AssistantMessage) -> None:
        item = chunk.get("item") or {}
        if item.get("type") != "reasoning":
            return
        block = self._block(chunk)
        if block is None:
            block = ThinkingContent(thinking="")
            partial.content.append(block)
        summary = "\n\n".join(
            str(part.get("text") or "")
            for part in item.get("summary") or []
            if isinstance(part, dict)
        )
        content = "\n\n".join(
            str(part.get("text") or "")
            for part in item.get("content") or []
            if isinstance(part, dict)
        )
        block.thinking = summary or content or block.thinking
        block.signature = json.dumps(item, ensure_ascii=False)
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id:
            self.by_id[item_id] = block

    def backfill(self, response: dict) -> None:
        """Azure omits ``encrypted_content`` from ``output_item.done`` and
        sends it only in ``response.completed`` — merge it into the stored
        reasoning item so the replay stays stateless."""
        output = response.get("output")
        if not isinstance(output, list):
            return
        for item in output:
            if not isinstance(item, dict) or item.get("type") != "reasoning":
                continue
            encrypted = item.get("encrypted_content")
            if not isinstance(encrypted, str) or not encrypted:
                continue
            block = self.by_id.get(str(item.get("id") or ""))
            if block is None or not block.signature:
                continue
            try:
                stored = json.loads(block.signature)
            except ValueError:
                continue
            if not isinstance(stored, dict) or stored.get("encrypted_content"):
                continue
            stored["encrypted_content"] = encrypted
            block.signature = json.dumps(stored, ensure_ascii=False)


def _append_text_delta(partial: AssistantMessage, delta: object) -> list[AssistantEvent]:
    if not isinstance(delta, str) or not delta:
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
    block.text += delta
    events.append(
        AssistantEvent(
            type="text_delta",
            partial=partial,
            content_index=partial.content.index(block),
            delta=delta,
        )
    )
    return events


def _finish_function_call(
    partial: AssistantMessage, calls: dict[str, ToolCall], item: dict
) -> AssistantEvent | None:
    if item.get("type") != "function_call":
        return None
    call = calls.get(str(item.get("call_id") or item.get("id") or ""))
    if call is None:
        return None
    try:
        call.arguments = json.loads(item.get("arguments") or "{}")
        call.arguments_error = None
    except ValueError:
        call.arguments = {}
        call.arguments_error = "invalid JSON arguments"
    return AssistantEvent(
        type="toolcall_end",
        partial=partial,
        content_index=partial.content.index(call),
        tool_call=call,
    )


def build_params(
    model: Model, messages: list[Message], tools: list[ToolDef], options: StreamOptions
) -> tuple[str, dict, dict]:
    # Responses rejects prompt + max_output_tokens over the window just like the
    # chat-completions family; fit the cap before serializing (see limits.py).
    options = fit_stream_options(model, messages, options, tools)
    instructions, items = to_responses_input(
        messages, supports_vision=model.supports_vision
    )
    body: dict = {
        "model": model.id,
        "input": items,
        "stream": True,
        "max_output_tokens": options.max_tokens or model.max_tokens,
    }
    if instructions:
        body["instructions"] = instructions
    if tools:
        body["tools"] = [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
            for tool in tools
        ]
    if options.thinking in _REASONING_EFFORTS:
        body["reasoning"] = {"effort": options.thinking}
    if model.reasoning and (
        options.thinking in _REASONING_EFFORTS or model.provider == "xai"
    ):
        # Without this the API sends reasoning items with no encrypted_content,
        # so a stateless (store:false) replay has nothing to put back.
        body["include"] = ["reasoning.encrypted_content"]
    headers = {
        "Authorization": bearer_auth(model, options),
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    if options.extra_headers:
        headers.update(options.extra_headers)
    if options.session_id:
        headers["x-opencode-session"] = options.session_id
    url = f"{model.base_url.rstrip('/')}/responses"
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

    calls: dict[str, ToolCall] = {}
    reasoning = _ResponsesReasoning()
    completed_status = "completed"

    async for chunk in chunks:
        if abort is not None and abort.aborted:
            partial.stop_reason = "aborted"
            yield AssistantEvent(type="error", partial=partial, reason="aborted")
            return
        kind = chunk.get("type")

        if kind == "response.created":
            response = chunk.get("response") or {}
            if isinstance(response.get("id"), str):
                partial.response_id = response["id"]

        elif kind == "response.output_item.added":
            for event in reasoning.handle(kind, chunk, partial):
                yield event
            item = chunk.get("item") or {}
            if item.get("type") == "function_call":
                call = ToolCall(
                    id=str(item.get("call_id") or item.get("id") or ""),
                    name=str(item.get("name") or ""),
                    arguments={},
                )
                calls[call.id] = call
                partial.content.append(call)
                yield AssistantEvent(
                    type="toolcall_start",
                    partial=partial,
                    content_index=len(partial.content) - 1,
                    tool_call=call,
                )

        elif kind == "response.output_text.delta":
            for event in _append_text_delta(partial, chunk.get("delta") or ""):
                yield event

        elif kind in (
            "response.reasoning_summary_text.delta",
            "response.reasoning_text.delta",
            "response.reasoning_summary_part.done",
        ):
            for event in reasoning.handle(kind, chunk, partial):
                yield event

        elif kind == "response.function_call_arguments.delta":
            item_id = str(chunk.get("item_id") or "")
            call = calls.get(item_id)
            if call is not None:
                fragment = chunk.get("delta") or ""
                call.arguments_error = (call.arguments_error or "") + fragment
                yield AssistantEvent(
                    type="toolcall_delta",
                    partial=partial,
                    content_index=partial.content.index(call),
                    delta=fragment,
                    tool_call=call,
                )

        elif kind == "response.output_item.done":
            reasoning.handle(kind, chunk, partial)
            event = _finish_function_call(partial, calls, chunk.get("item") or {})
            if event is not None:
                yield event

        elif kind in ("response.completed", "response.incomplete"):
            response = chunk.get("response") or {}
            # OpenAI's own stream ends a truncated turn with a distinct
            # ``response.incomplete`` event; some compatible servers instead
            # report ``status: "incomplete"`` on ``response.completed"``.
            completed_status = (
                "incomplete"
                if kind == "response.incomplete"
                else str(response.get("status") or "completed")
            )
            reasoning.backfill(response)
            usage = response.get("usage") or {}
            partial.usage.input = usage.get("input_tokens", 0) or 0
            partial.usage.output = usage.get("output_tokens", 0) or 0
            details = usage.get("input_tokens_details") or {}
            partial.usage.cache_read = details.get("cached_tokens", 0) or 0

        elif kind in ("response.failed", "error"):
            response = chunk.get("response") or {}
            error = response.get("error") or chunk.get("error") or {}
            partial.stop_reason = "error"
            partial.error_message = str(error.get("message") or "provider error")
            yield AssistantEvent(type="error", partial=partial, reason="error")
            return

    for block in partial.content:
        if isinstance(block, ThinkingContent):
            yield AssistantEvent(
                type="thinking_end", partial=partial, content_index=partial.content.index(block)
            )

    has_calls = any(isinstance(block, ToolCall) for block in partial.content)
    if partial.stop_reason == "pending":
        if completed_status == "incomplete":
            # Truncation wins over calls: the loop synthesises an is_error
            # result per call instead of executing a half-parsed one.
            partial.stop_reason = "length"
        else:
            partial.stop_reason = "tool_use" if has_calls else "stop"
    yield AssistantEvent(type="done", partial=partial, reason=partial.stop_reason)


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
    url, headers, body = build_params(model, messages, tools, options)
    client = get_shared_async_client()
    response = await post_stream(client, url, headers, body, abort=options.abort)
    try:
        async for event in _events_from_chunks(
            model, _chunk_stream(response), options.abort
        ):
            yield event
    finally:
        await response.aclose()
