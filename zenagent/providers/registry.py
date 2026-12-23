
from __future__ import annotations

r"""Provider registry: api → stream-fn dispatch and the never-raise wrapper.

Two small pieces that every model API meets at the boundary:

* ``stream_fn_for``: dispatch a catalog ``Model`` to its adapter's ``stream``
  function by ``model.api``. The mapping lives in the module-level
  ``_REGISTRY`` dict; later adapters (e.g. anthropic-messages) plug in with
  ``register_stream_fn`` instead of editing dispatch logic.
* ``safe_stream``: wrap any stream fn so the consumer's ``async for`` never
  sees an exception. If the fn raises — before the first event or mid-stream,
  e.g. a connection reset after deltas already flowed — exactly one terminal
  event is produced instead, carrying whatever was known: the last live
  ``partial`` snapshot, or a minimal shell message when not even that exists.
  ``Aborted`` (cooperative cancellation) maps to ``reason="aborted"``; any
  other ``Exception`` maps to ``reason="error"``. A fn that raises *after* its terminal event yields no
  second terminal (defensive; a well-formed fn never does this).

``default_client`` is re-exported from ``transport`` so callers need only
import this module.
"""

import contextlib
from collections.abc import AsyncIterator, Callable

from zenagent.clock import now_ms
from zenagent.events import Aborted, AssistantEvent
from zenagent.providers import (
    anthropic_messages,
    google_generative_ai,
    openai_completions,
    openai_responses,
)
from zenagent.providers.catalog import Model
from zenagent.providers.stream_options import (
    NoModelSelectedError,
    StreamOptions,
)
from zenagent.providers.transport import default_client
from zenagent.types import AssistantMessage, Message, ToolDef, Usage
from zenagent.usage_hook import emit_usage

__all__ = [
    "StreamFn",
    "default_client",
    "register_stream_fn",
    "safe_stream",
    "stream_fn_for",
]

#: A model API's streaming entry point.
StreamFn = Callable[
    [Model, list[Message], list[ToolDef], StreamOptions],
    AsyncIterator[AssistantEvent],
]

#: api name → stream fn. Mutable on purpose: ``register_stream_fn`` extends it.
_REGISTRY: dict[str, StreamFn] = {
    "openai-completions": openai_completions.stream,
    "anthropic-messages": anthropic_messages.stream,
    "openai-responses": openai_responses.stream,
    "google-generative-ai": google_generative_ai.stream,
}

#: Exception-message cap for error partials.
_MAX_ERROR_MESSAGE = 500


def _describe_exception(exc: BaseException) -> str:
    """``Type: detail`` for an error partial, digging out empty messages.

    httpx can wrap a transport failure in an exception with no text
    (``ConnectError('')`` around ``httpcore.ConnectError(EndOfStream())``).
    Formatting only ``str(exc)`` stores "ConnectError: " — a message that
    names neither the cause nor anything retry classification can match.
    """
    detail = str(exc).strip()
    if not detail:
        cause = exc.__cause__ or exc.__context__
        detail = repr(cause) if cause is not None else repr(exc)
    return f"{type(exc).__name__}: {detail}"[:_MAX_ERROR_MESSAGE]


def register_stream_fn(api: str, fn: StreamFn) -> None:
    """Register (or replace) the stream fn for ``api``."""
    _REGISTRY[api] = fn


def stream_fn_for(model: Model | None) -> StreamFn:
    """Return the registered stream fn for ``model.api``.

    ``None`` (no model selected — the desktop shell's keyless first boot)
    returns a stream that raises :class:`NoModelSelectedError` immediately, so
    a prompt fails through the ordinary terminal-error path instead of dying
    on an attribute of ``None``. Raises KeyError naming the api when no
    adapter is registered.
    """
    if model is None:
        return _no_model_stream
    try:
        return _REGISTRY[model.api]
    except KeyError:
        raise KeyError(f"no stream fn registered for api {model.api!r}") from None


async def _no_model_stream(
    model: Model | None,
    messages: list[Message],
    tools: list[ToolDef],
    options: StreamOptions,
) -> AsyncIterator[AssistantEvent]:
    """Stand-in for an unselected model: fails before any request is built."""
    raise NoModelSelectedError("no model selected (pick one with /model)")
    yield  # unreachable: keeps this an async generator


def _error_partial(model: Model | None, error_message: str) -> AssistantMessage:
    """Minimal shell message for a fn that died before yielding anything."""
    return AssistantMessage(
        content=[],
        provider=getattr(model, "provider", "") or "",
        model=getattr(model, "id", "") or "",
        usage=Usage(),
        stop_reason="error",
        timestamp=now_ms(),
        error_message=error_message,
    )


def _terminal_error(
    model: Model | None,
    last_partial: AssistantMessage | None,
    *,
    reason: str,
    error_message: str,
) -> AssistantEvent:
    """Build the single terminal error event, preserving accumulated content."""
    partial = (
        last_partial
        if last_partial is not None
        else _error_partial(model, error_message)
    )
    partial.stop_reason = "aborted" if reason == "aborted" else "error"
    partial.error_message = error_message
    return AssistantEvent(type="error", partial=partial, reason=partial.stop_reason)


async def _close_stream(stream: AsyncIterator[AssistantEvent]) -> None:
    """Close an adapter's async iterator without masking its terminal event.

    Adapters release their HTTP response in ``finally: await response.aclose()``.
    That code only runs when the async generator is closed, so safe_stream must
    close the source itself: consumers stop at the terminal event, and a source
    left suspended at that yield would pin its connection in the shared pool.
    """
    aclose = getattr(stream, "aclose", None)
    if aclose is None:
        return
    with contextlib.suppress(Exception):
        await aclose()


async def safe_stream(
    fn: StreamFn,
    model: Model | None,
    messages: list[Message],
    tools: list[ToolDef],
    options: StreamOptions,
) -> AsyncIterator[AssistantEvent]:
    """Drive ``fn`` and re-yield its events; never let an exception escape.

    If ``fn`` raises at any point, yield one terminal event
    ``type="error", reason="error"`` whose ``partial`` carries what was known
    — the last event's live snapshot (with ``stop_reason``/``error_message``
    filled in) when events had already flowed, else a minimal shell message
    naming the failure. If the fn raised after already emitting a terminal
    event, stop without a second one. Only ``Exception`` is converted;
    ``BaseException`` (task cancellation, KeyboardInterrupt) deliberately
    propagates so cooperative cancellation keeps working.
    """
    last_partial: AssistantMessage | None = None
    saw_terminal = False
    stream = fn(model, messages, tools, options)  # type: ignore[arg-type]
    closed = False
    try:
        # A None model only ever reaches the registry's no-model stream (which
        # accepts it); concrete adapters are driven with a real model.
        async for event in stream:
            last_partial = event.partial
            if event.type in ("done", "error"):
                saw_terminal = True
                await emit_usage(event.partial, session_id=options.session_id)
                # Consumers break on a terminal event. Close the source first
                # so the adapter's response.aclose() runs instead of leaving
                # the response (and its HTTP pool slot) suspended.
                await _close_stream(stream)
                closed = True
            yield event
    except Aborted as exc:
        if saw_terminal:
            return
        terminal = _terminal_error(
            model, last_partial, reason="aborted", error_message=str(exc) or "aborted"
        )
        await emit_usage(terminal.partial, session_id=options.session_id)
        yield terminal
    except Exception as exc:  # noqa: BLE001 - converting ANY fn exception is the contract
        if saw_terminal:
            return
        error_message = _describe_exception(exc)
        terminal = _terminal_error(
            model, last_partial, reason="error", error_message=error_message
        )
        await emit_usage(terminal.partial, session_id=options.session_id)
        yield terminal
    finally:
        if not closed:
            await _close_stream(stream)
