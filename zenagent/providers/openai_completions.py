"""OpenAI-compatible chat-completions adapter.

Speaks the OpenAI ``/chat/completions`` wire dialect for every catalog
model whose ``api`` is ``openai-completions`` (plain OpenAI-compatible,
Z.AI GLM coding, DeepSeek, the OpenCode gateway …). Dialect quirks are
carried by :class:`~zenagent.providers.compat.CompatFlags`; this module
never looks at base_urls.

Two halves, both free of network code — the shared httpx/SSE transport
in ``transport.py`` does the I/O:

* Request side: ``to_request_messages`` maps the unified message model
  onto OpenAI message JSON, ``build_params`` assembles the request body
  from a catalog ``Model`` + ``StreamOptions`` under a dialect's compat
  flags (messages themselves are merged by the caller).
* Stream side: ``stream`` is the single public entry (one ``post_stream``
  call, SSE data payloads → parsed chunks → events); the pure chunk→event
  delta assembly lives in ``_events_from_chunks``, which the offline
  fixture tests drive directly, without HTTP.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass

import httpx

from zenagent.clock import now_ms
from zenagent.events import AbortToken, AssistantEvent
from zenagent.providers.catalog import Model
from zenagent.providers.compat import CompatFlags, normalize_thinking
from zenagent.providers.history import (
    EMPTY_TOOL_OUTPUT,
    IMAGE_ONLY_TOOL_OUTPUT,
    downgrade_unsupported_images,
    replayable,
    tool_image_caption,
)
from zenagent.providers.limits import fit_stream_options
from zenagent.providers.stream_options import StreamOptions, bearer_auth
from zenagent.providers.transport import (
    get_shared_async_client,
    iter_sse_data,
    parse_usage,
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

__all__ = ["StreamOptions", "build_params", "stream", "to_request_messages"]


# ---------------------------------------------------------------------------
# Request side
# ---------------------------------------------------------------------------


def _image_part(block: ImageContent) -> dict:
    """One OpenAI multimodal image part (a data URL)."""
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{block.mime_type};base64,{block.data}"},
    }


def _user_content(content: str | list) -> str | list[dict]:
    """User content: plain string, or OpenAI multimodal content parts."""
    if isinstance(content, str):
        return content
    parts: list[dict] = []
    for block in content:
        if isinstance(block, TextContent):
            parts.append({"type": "text", "text": block.text})
        else:
            parts.append(_image_part(block))
    return parts


def _assistant_request_message(message: AssistantMessage, compat: CompatFlags) -> dict:
    """Split assistant content blocks into text / tool_calls / reasoning.

    ``content`` is the newline-joined text; it is ``None`` only when the turn
    carries tool calls and no text (the OpenAI shape). A turn with neither
    text nor tool calls sends ``""``: a strict endpoint rejects
    ``content: null`` there (DeepSeek: ``400 Invalid assistant message:
    content or tool_calls must be set``), and a thinking-only turn is still a
    legal assistant turn once its content is a string. Tool arguments are
    serialized to a JSON string; a ToolCall whose arguments failed to parse
    degrades to ``"{}"`` so the request stays well-formed. DeepSeek reasoner
    additionally requires the thinking text echoed back as
    ``reasoning_content`` on assistant turns.
    """
    texts = [b.text for b in message.content if isinstance(b, TextContent)]
    thinking = [b.thinking for b in message.content if isinstance(b, ThinkingContent)]
    calls = [b for b in message.content if isinstance(b, ToolCall)]

    request: dict = {
        "role": "assistant",
        # content: null is only legal next to tool_calls; otherwise "" keeps a
        # thinking-only or empty turn acceptable to strict providers.
        "content": "\n".join(texts) if texts or not calls else None,
    }
    if calls:
        request["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": (
                        "{}"
                        if call.arguments_error is not None
                        else json.dumps(call.arguments)
                    ),
                },
            }
            for call in calls
        ]
    if thinking:
        replay = None
        for block in message.content:
            if isinstance(block, ThinkingContent):
                replay = _decode_replay_signature(block.signature)
                if replay is not None:
                    break
        if replay is None and compat.requires_reasoning_content_on_assistant:
            replay = ("field", "reasoning_content")
        if replay is not None:
            kind, payload = replay
            if kind == "details":
                request["reasoning_details"] = payload
            elif kind == "opaque":
                request["reasoning_opaque"] = payload
            else:
                request[str(payload)] = "\n".join(thinking)
    return request


def to_request_messages(
    messages: list[Message],
    compat: CompatFlags,
    *,
    supports_vision: bool,
) -> list[dict]:
    """Map unified messages onto OpenAI chat-completions message JSON.

    Timestamps and bookkeeping fields (provider, usage, is_error, …) are
    dropped: the wire format carries only what the API needs. Tools do
    not appear here — they ride in the request params via ``build_params``.

    A ``tool`` message carries string content only. A vision model therefore
    receives a tool's images in one user turn right after the run of tool
    results (the caption names the tool and call); the tool message itself
    says ``(see attached image)`` when it has no text. A text-only model gets
    placeholders instead of images, and an entirely empty result says
    ``(no tool output)`` — some endpoints reject empty tool content.
    """
    messages = downgrade_unsupported_images(
        messages, supports_vision=supports_vision
    )
    request: list[dict] = []
    # Image parts collected from the current run of tool results; flushed
    # as one user turn once the run ends.
    image_parts: list[dict] = []

    def flush_images() -> None:
        if image_parts:
            request.append({"role": "user", "content": list(image_parts)})
            image_parts.clear()

    for message in messages:
        if not isinstance(message, ToolResultMessage):
            flush_images()
        if isinstance(message, SystemMessage):
            request.append({"role": "system", "content": message.content})
        elif isinstance(message, UserMessage):
            request.append({"role": "user", "content": _user_content(message.content)})
        elif isinstance(message, AssistantMessage):
            request.append(_assistant_request_message(message, compat))
        else:
            text = "\n".join(
                b.text for b in message.content if isinstance(b, TextContent)
            )
            images = [b for b in message.content if isinstance(b, ImageContent)]
            if text.strip():
                content = text
            elif images:
                content = IMAGE_ONLY_TOOL_OUTPUT
            else:
                content = EMPTY_TOOL_OUTPUT
            request.append(
                {
                    "role": "tool",
                    "tool_call_id": message.tool_call_id,
                    "content": content,
                }
            )
            if images:
                image_parts.append(
                    {
                        "type": "text",
                        "text": tool_image_caption(
                            message.tool_name, message.tool_call_id, len(images)
                        ),
                    }
                )
                image_parts.extend(_image_part(block) for block in images)
    flush_images()
    return request


def _apply_thinking_dialect(
    params: dict, model: Model, options: StreamOptions, compat: CompatFlags
) -> None:
    """Emit the dialect's thinking controls into ``params`` in place."""
    level = normalize_thinking(options.thinking)
    if compat.thinking_format == "zai" and model.reasoning:
        params["thinking"] = (
            {"type": "enabled", "clear_thinking": False}
            if level is not None
            else {"type": "disabled"}
        )
        if compat.supports_reasoning_effort and level is not None:
            params["reasoning_effort"] = level
        return
    if compat.thinking_format == "deepseek" and model.reasoning:
        params["thinking"] = (
            {"type": "enabled"} if level is not None else {"type": "disabled"}
        )
        if compat.supports_reasoning_effort and level is not None:
            params["reasoning_effort"] = level
        return
    if (
        compat.thinking_format is None
        and compat.supports_reasoning_effort
        and level is not None
    ):
        # No thinking dialect: reasoning effort is the only control.
        params["reasoning_effort"] = level


def build_params(
    model: Model, tools: list[ToolDef], options: StreamOptions, compat: CompatFlags
) -> dict:
    """Assemble the chat-completions request body (without messages).

    The caller merges ``to_request_messages`` output into the returned
    dict under ``messages``. Output-token cap: ``options.max_tokens``
    overrides ``model.max_tokens`` (the catalog default) and is written
    under the dialect's ``max_tokens_field``. ``tool_choice`` is not set
    in v1.
    """
    params: dict = {"model": model.id, "stream": True}
    if compat.supports_usage_in_streaming:
        params["stream_options"] = {"include_usage": True}

    max_tokens = model.max_tokens if options.max_tokens is None else options.max_tokens
    if max_tokens:
        params[compat.max_tokens_field] = max_tokens
    if options.temperature is not None:
        params["temperature"] = options.temperature

    _apply_thinking_dialect(params, model, options, compat)

    if tools:
        params["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in tools
        ]
        if compat.zai_tool_stream:
            params["tool_stream"] = True
    return params


# ---------------------------------------------------------------------------
# Stream side: parsed SSE chunks → AssistantEvent
# ---------------------------------------------------------------------------

#: Reasoning output field candidates, in priority order (deepseek/llama.cpp
#: style ``reasoning_content`` first, then ``reasoning``, then
#: ``reasoning_text``). Per chunk the first non-empty string wins — some
#: servers echo the same text into two fields at once.
_REASONING_FIELDS = ("reasoning_content", "reasoning", "reasoning_text")

#: Known finish_reason values → unified StopReason; unknown values degrade
#: to "error" with a message naming the raw value (see _map_finish_reason).
_FINISH_REASON_MAP: dict[str, StopReason] = {
    "stop": "stop",
    "length": "length",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
}


@dataclass
class _ToolBlock:
    """One tool call being assembled from streamed argument fragments."""

    #: The wire ``index`` the fragments carry (None when routed by id).
    index: int | None
    call: ToolCall
    arguments_text: str = ""


def _reasoning_fragment(delta: dict) -> tuple[str, str | None]:
    """First non-empty reasoning fragment in a chunk delta, with its field.

    Returns ``("", None)`` when the delta carries no reasoning text.
    """
    for field in _REASONING_FIELDS:
        value = delta.get(field)
        if isinstance(value, str) and value:
            return value, field
    return "", None


def _decode_reasoning_detail(raw: object) -> dict | None:
    """One streamed ``reasoning_details`` entry, or None when malformed.

    Mirrors pi-ai's validator: ``reasoning.summary`` / ``reasoning.encrypted``
    / ``reasoning.text`` (a signature-only delta normalizes to ``text: ""``).
    """
    if not isinstance(raw, dict):
        return None
    id_ = raw.get("id")
    if id_ is not None and not isinstance(id_, str):
        return None
    if "format" in raw and not isinstance(raw.get("format"), str):
        return None
    index = raw.get("index")
    if index is not None and (isinstance(index, bool) or not isinstance(index, (int, float))):
        return None
    kind = raw.get("type")
    if kind == "reasoning.summary":
        return dict(raw) if isinstance(raw.get("summary"), str) else None
    if kind == "reasoning.encrypted":
        return dict(raw) if isinstance(raw.get("data"), str) else None
    if kind == "reasoning.text":
        text = raw.get("text")
        signature = raw.get("signature")
        if isinstance(text, str) and (signature is None or isinstance(signature, str)):
            return dict(raw)
        if text is None and isinstance(signature, str) and signature:
            return {**raw, "text": ""}
    return None


def _fill_detail_fields(target: dict, source: dict) -> None:
    if target.get("id") is None and source.get("id") is not None:
        target["id"] = source["id"]
    if not target.get("format") and source.get("format"):
        target["format"] = source["format"]
    if target.get("index") is None and source.get("index") is not None:
        target["index"] = source["index"]


def _append_reasoning_detail(details: list, detail: dict) -> None:
    """Merge streamed deltas: same-index text/summary chunks extend the last entry."""
    last = details[-1] if details else None
    same_index = (
        last is not None
        and (detail.get("index") is None
             or last.get("index") is None
             or detail.get("index") == last.get("index"))
    )
    kind = detail.get("type")
    if same_index and kind == last.get("type") == "reasoning.text":
        last["text"] = str(last.get("text") or "") + str(detail.get("text") or "")
        if detail.get("signature") and not last.get("signature"):
            last["signature"] = detail["signature"]
        _fill_detail_fields(last, detail)
        return
    if same_index and kind == last.get("type") == "reasoning.summary":
        last["summary"] = str(last.get("summary") or "") + str(detail.get("summary") or "")
        _fill_detail_fields(last, detail)
        return
    details.append(dict(detail))


def _encode_replay_signature(
    field: str | None, details: list | None, opaque: str | None
) -> str | None:
    """``ThinkingContent.signature`` for openai-completions.

    The plain wire field name (``reasoning_content`` / ``reasoning`` /
    ``reasoning_text``), a JSON array for OpenRouter ``reasoning_details``, or a
    JSON object for Copilot ``reasoning_opaque`` — the same three shapes pi-ai
    stores in ``thinkingSignature``.
    """
    if details is not None:
        return json.dumps(details, ensure_ascii=False)
    if opaque is not None:
        payload: dict = {"reasoning_opaque": opaque}
        if field is not None:
            payload["field"] = field
        return json.dumps(payload, ensure_ascii=False)
    return field


def _decode_replay_signature(signature: str | None) -> tuple[str, object] | None:
    """``("field", name)`` / ``("details", list)`` / ``("opaque", value)``."""
    if not signature:
        return None
    if signature in _REASONING_FIELDS:
        return ("field", signature)
    head = signature[:1]
    if head not in ("[", "{"):
        return None
    try:
        parsed = json.loads(signature)
    except ValueError:
        return None
    if head == "[":
        if (
            isinstance(parsed, list)
            and parsed
            and all(_decode_reasoning_detail(entry) is not None for entry in parsed)
        ):
            return ("details", parsed)
        return None
    if not isinstance(parsed, dict):
        return None
    opaque = parsed.get("reasoning_opaque")
    if not isinstance(opaque, str) or not opaque:
        return None
    field = parsed.get("field")
    if field is not None and (not isinstance(field, str) or field not in _REASONING_FIELDS):
        return None
    return ("opaque", opaque)


class _ThinkingStream:
    """One turn's reasoning deltas and the replay data they add up to.

    The block's ``signature`` is sealed when the block closes: the plain wire
    field name it arrived on, or the structured replay payload
    (``reasoning_details`` / ``reasoning_opaque``) when the stream carried one.
    """

    __slots__ = ("block", "details", "field", "opaque", "open")

    def __init__(self) -> None:
        self.block: ThinkingContent | None = None
        self.open = False
        self.field: str | None = None
        self.details: list | None = None
        self.opaque: str | None = None

    def feed(self, delta: dict, model: Model) -> str | None:
        """Fold one chunk's reasoning fields; returns text to append, if any."""
        fragment, field = _reasoning_fragment(delta)
        if field == "reasoning" and model.provider == "opencode-go":
            field = "reasoning_content"
        if fragment:
            self.field = field
        details_delta = delta.get("reasoning_details")
        if isinstance(details_delta, list):
            for raw_detail in details_delta:
                detail = _decode_reasoning_detail(raw_detail)
                if detail is None:
                    continue
                if self.details is None:
                    self.details = []
                _append_reasoning_detail(self.details, detail)
        opaque_delta = delta.get("reasoning_opaque")
        if isinstance(opaque_delta, str) and opaque_delta:
            self.opaque = opaque_delta
        return fragment or None

    def touched(self) -> bool:
        return self.block is not None or bool(self.field or self.details is not None or self.opaque)

    def seal(self) -> None:
        if self.block is not None:
            signature = _encode_replay_signature(self.field, self.details, self.opaque)
            if signature:
                self.block.signature = signature


def _wire_index(item: dict) -> int | None:
    """The item's tool ``index`` if present and a sane non-negative int."""
    value = item.get("index")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _find_tool_block(blocks: list[_ToolBlock], item: dict) -> _ToolBlock | None:
    """Locate the block a tool-call fragment belongs to.

    Tracking is by chunk ``index`` first (OpenAI semantics); when the item
    carries no index, fall back to its ``id``.
    """
    index = _wire_index(item)
    if index is not None:
        return next((b for b in blocks if b.index == index), None)
    call_id = item.get("id")
    if isinstance(call_id, str) and call_id:
        return next((b for b in blocks if b.call.id == call_id), None)
    return None


def _index_of(content: list, block: object) -> int:
    """Position of ``block`` in ``partial.content``, by identity.

    Content blocks are dataclasses (value equality); two same-shaped blocks
    must never be confused, so lookup is identity-based.
    """
    for i, item in enumerate(content):
        if item is block:
            return i
    raise AssertionError("block is not in partial.content")


def _finalize_tool_arguments(block: _ToolBlock) -> None:
    """Parse the accumulated argument string into ``call.arguments``.

    Invalid JSON (or a non-object JSON value) degrades to ``arguments={}``
    plus ``arguments_error`` quoting up to 200 characters of the raw text;
    the stream itself completes normally. A call that streamed no argument
    text at all keeps the ``{}`` placeholder without an error.
    """
    call = block.call
    if not block.arguments_text:
        return
    try:
        arguments = json.loads(block.arguments_text)
    except json.JSONDecodeError:
        call.arguments = {}
        call.arguments_error = (
            f"invalid JSON arguments: {block.arguments_text[:200]}"
        )
        return
    if not isinstance(arguments, dict):
        call.arguments = {}
        call.arguments_error = (
            f"tool arguments are not a JSON object: {block.arguments_text[:200]}"
        )
        return
    call.arguments = arguments


def _map_finish_reason(raw: str | None) -> tuple[StopReason, str | None]:
    """Map the wire ``finish_reason`` onto a unified StopReason.

    Returns ``(stop_reason, error_message)``; a missing or unrecognized
    finish_reason is an error. A gateway that drops the final frame must not
    make a truncated answer look like a normal completion.
    """
    if raw is None:
        return "error", "stream ended without finish_reason"
    mapped = _FINISH_REASON_MAP.get(raw)
    if mapped is not None:
        return mapped, None
    return "error", f"unknown finish_reason: {raw!r}"


def _response_id_from_chunk(chunk: dict, current: str | None) -> str | None:
    if current is not None:
        return current
    value = chunk.get("id")
    if isinstance(value, str) and value:
        return value
    return current


def _chunk_error_event(
    partial: AssistantMessage, chunk: dict
) -> AssistantEvent | None:
    error = chunk.get("error")
    if not error:
        return None
    if isinstance(error, dict):
        message = (
            error.get("message") or error.get("code") or error.get("type") or "provider error"
        )
    else:
        message = error
    partial.stop_reason = "error"
    partial.error_message = str(message)
    return AssistantEvent(type="error", partial=partial, reason="error")


async def _events_from_chunks(
    model: Model,
    chunks: AsyncIterable[dict],
    abort: AbortToken | None = None,
) -> AsyncIterator[AssistantEvent]:
    """Assemble parsed chat-completion chunks into the event stream.

    This is the pure parsing core behind :func:`stream` and the offline
    fixture tests: ``chunks`` is an async iterable of already-parsed JSON
    chunk dicts, and ``abort`` is checked between chunks. Every event
    carries the same live ``partial`` AssistantMessage, mutated in place —
    consumers always see a ready snapshot. Block rules:

    * thinking precedes text in ``partial.content``; a reasoning delta that
      arrives after text started still appends to the (lazily created,
      re-positioned) thinking block;
    * an open thinking block ends when the first text delta or tool call
      starts (or at stream end); an open text block ends when the first
      tool call starts (or at stream end);
    * tool calls are tracked by wire ``index`` (fallback ``id``); argument
      fragments accumulate as a string and are parsed once at stream end.
    """
    partial = AssistantMessage(
        content=[],
        provider=model.provider,
        model=model.id,
        usage=Usage(),
        stop_reason="pending",
        timestamp=now_ms(),
    )
    yield AssistantEvent(type="start", partial=partial)

    reasoning = _ThinkingStream()
    text: TextContent | None = None
    text_open = False
    tool_blocks: list[_ToolBlock] = []
    finish_reason: str | None = None

    async for chunk in chunks:
        if abort is not None and abort.aborted:
            partial.stop_reason = "aborted"
            yield AssistantEvent(type="error", partial=partial, reason="aborted")
            return
        if not isinstance(chunk, dict):
            continue
        partial.response_id = _response_id_from_chunk(chunk, partial.response_id)
        if (error_event := _chunk_error_event(partial, chunk)) is not None:
            yield error_event
            return
        usage_raw = chunk.get("usage")
        if isinstance(usage_raw, dict):
            partial.usage = parse_usage(usage_raw, model.cost)
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices:
            continue
        choice = choices[0]
        if not isinstance(choice, dict):
            continue
        raw_finish = choice.get("finish_reason")
        if isinstance(raw_finish, str) and raw_finish:
            finish_reason = raw_finish
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            continue

        # Reasoning before content within each chunk: thinking precedes text.
        fragment = reasoning.feed(delta, model)
        if reasoning.touched() and reasoning.block is None:
            reasoning.block = ThinkingContent(thinking="")
            # pi's rule: the thinking block must precede the text block in
            # content, so a late block is inserted before first text.
            for i, existing in enumerate(partial.content):
                if isinstance(existing, TextContent):
                    partial.content.insert(i, reasoning.block)
                    break
            else:
                partial.content.append(reasoning.block)
            reasoning.open = True
            yield AssistantEvent(
                type="thinking_start",
                partial=partial,
                content_index=_index_of(partial.content, reasoning.block),
            )
        if fragment and reasoning.block is not None:
            reasoning.block.thinking += fragment
            yield AssistantEvent(
                type="thinking_delta",
                partial=partial,
                content_index=_index_of(partial.content, reasoning.block),
                delta=fragment,
            )

        content_fragment = delta.get("content")
        if isinstance(content_fragment, str) and content_fragment:
            if reasoning.open:  # text starts: the thinking block ends here
                reasoning.seal()
                yield AssistantEvent(
                    type="thinking_end",
                    partial=partial,
                    content_index=_index_of(partial.content, reasoning.block),
                    content=reasoning.block.thinking,
                )
                reasoning.open = False
            if text is None:
                text = TextContent(text="")
                partial.content.append(text)
                text_open = True
                yield AssistantEvent(
                    type="text_start",
                    partial=partial,
                    content_index=_index_of(partial.content, text),
                )
            text.text += content_fragment
            yield AssistantEvent(
                type="text_delta",
                partial=partial,
                content_index=_index_of(partial.content, text),
                delta=content_fragment,
            )

        raw_calls = delta.get("tool_calls")
        if isinstance(raw_calls, list):
            for item in raw_calls:
                if not isinstance(item, dict):
                    continue
                function = item.get("function")
                function = function if isinstance(function, dict) else {}
                block = _find_tool_block(tool_blocks, item)
                if block is None:
                    if reasoning.open:
                        reasoning.seal()
                        yield AssistantEvent(
                            type="thinking_end",
                            partial=partial,
                            content_index=_index_of(partial.content, reasoning.block),
                            content=reasoning.block.thinking,
                        )
                        reasoning.open = False
                    if text_open:
                        yield AssistantEvent(
                            type="text_end",
                            partial=partial,
                            content_index=_index_of(partial.content, text),
                            content=text.text,
                        )
                        text_open = False
                    call_id = item.get("id")
                    block = _ToolBlock(
                        index=_wire_index(item),
                        call=ToolCall(
                            id=(
                                call_id
                                if isinstance(call_id, str) and call_id
                                else f"call_{len(tool_blocks)}"
                            ),
                            name="",
                            arguments={},
                        ),
                    )
                    partial.content.append(block.call)
                    tool_blocks.append(block)
                    yield AssistantEvent(
                        type="toolcall_start",
                        partial=partial,
                        content_index=_index_of(partial.content, block.call),
                        tool_call=block.call,
                    )
                name = function.get("name")
                if isinstance(name, str) and name and not block.call.name:
                    block.call.name = name
                arguments_fragment = function.get("arguments")
                if isinstance(arguments_fragment, str) and arguments_fragment:
                    block.arguments_text += arguments_fragment
                    yield AssistantEvent(
                        type="toolcall_delta",
                        partial=partial,
                        content_index=_index_of(partial.content, block.call),
                        delta=arguments_fragment,
                        tool_call=block.call,
                    )

    # Chunks exhausted: close open blocks in content order (thinking before
    # text when both are somehow still open), assemble tool arguments once,
    # and emit the terminal event.
    for position, block in enumerate(partial.content):
        if block is reasoning.block and reasoning.open:
            reasoning.seal()
            yield AssistantEvent(
                type="thinking_end",
                partial=partial,
                content_index=position,
                content=block.thinking,
            )
            reasoning.open = False
        elif block is text and text_open:
            yield AssistantEvent(
                type="text_end",
                partial=partial,
                content_index=position,
                content=block.text,
            )
            text_open = False
        elif isinstance(block, ToolCall):
            tool_block = next(t for t in tool_blocks if t.call is block)
            _finalize_tool_arguments(tool_block)
            yield AssistantEvent(
                type="toolcall_end",
                partial=partial,
                content_index=position,
                tool_call=block,
            )

    stop_reason, error_message = _map_finish_reason(finish_reason)
    partial.stop_reason = stop_reason
    if error_message is not None:
        partial.error_message = error_message
    yield AssistantEvent(
        type="done" if stop_reason != "error" else "error",
        partial=partial,
        reason=stop_reason,
    )


async def _chunk_stream(response: httpx.Response) -> AsyncIterator[dict]:
    """Yield parsed JSON chunks from a response's SSE data payloads.

    ``aiter_lines`` strips line terminators, so they are re-attached before
    the text goes through ``iter_sse_data`` (which consumes ``[DONE]``).
    Payloads that are not valid JSON are skipped silently — defensive
    against keep-alive noise some gateways inject into data frames.
    """

    async def _lines() -> AsyncIterator[str]:
        async for line in response.aiter_lines():
            yield f"{line}\n"

    async for payload in iter_sse_data(_lines()):
        try:
            yield json.loads(payload)
        except ValueError:  # json.JSONDecodeError subclasses ValueError
            continue


async def stream(
    model: Model,
    messages: list[Message],
    tools: list[ToolDef],
    options: StreamOptions,
) -> AsyncIterator[AssistantEvent]:
    """Stream one completion from an OpenAI-compatible endpoint.

    The single public entry: builds the request body (request side above),
    makes exactly one ``post_stream`` call, and drives
    :func:`_events_from_chunks` over the parsed SSE chunks. The ``partial``
    of the terminal ``done`` (reason "stop"/"length"/"tool_use") or
    ``error`` (reason "error"/"aborted") event is the final AssistantMessage
    with usage and stop_reason complete. A non-empty ``options.session_id``
    is sent as the gateway's ``x-opencode-session`` header.

    The transcript is projected through ``replayable`` first: failed/aborted
    turns and dangling tool calls that the UI keeps for the user must never
    reach a provider. Images a tool returned follow the tool messages as one
    user turn for a vision model, and become placeholders otherwise.
    """
    messages = replayable(messages)
    options = fit_stream_options(model, messages, options, tools)
    params = build_params(model, tools, options, model.compat)
    params["messages"] = to_request_messages(
        messages, model.compat, supports_vision=model.supports_vision
    )

    headers = {
        "Authorization": bearer_auth(model, options),
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    if options.extra_headers:
        headers.update(options.extra_headers)
    if options.session_id:
        headers["x-opencode-session"] = options.session_id
    url = f"{model.base_url.rstrip('/')}/chat/completions"

    client = get_shared_async_client()
    response = await post_stream(client, url, headers, params, abort=options.abort)
    try:
        async for event in _events_from_chunks(
            model, _chunk_stream(response), options.abort
        ):
            yield event
    finally:
        await response.aclose()
