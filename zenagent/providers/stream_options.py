"""Vendor-neutral per-call streaming options.

Lives outside any single adapter: the agent loop, the registry, every
provider adapter, and the harness all speak this one type, so it must
not be homed in a concrete dialect module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from zenagent.events import AbortToken

if TYPE_CHECKING:
    from zenagent.providers.catalog import Model

__all__ = [
    "MissingApiKeyError",
    "NoModelSelectedError",
    "StreamOptions",
    "bearer_auth",
]


class NoModelSelectedError(RuntimeError):
    """A run started with no model selected (the desktop's keyless first boot).

    Raised by the registry's no-model stream before any network I/O; the
    ``error_notice`` classifier turns the message into an actionable headline
    instead of a provider-failure report.
    """


class MissingApiKeyError(RuntimeError):
    """A run's provider needs an API key and none is configured.

    Raised by :func:`bearer_auth` before the request is built: an empty key
    would otherwise be sent as ``Authorization: Bearer `` and die inside httpx
    as an ``Illegal header value`` the user cannot act on.
    """


def bearer_auth(model: Model | None, options: StreamOptions) -> str:
    """The ``Authorization`` header value, refusing to authenticate with an
    empty key.

    A caller that supplies its own ``Authorization`` through ``extra_headers``
    (SDK embedders routing through a gateway) bypasses the check — this helper
    only guards the header this module itself composes. In that case it returns
    the empty string (a legal header value the caller's merge overwrites, or a
    harmless no-op if their key spelling differs in case), never an illegal
    ``"Bearer "``.

    Guards the OpenAI family only: the Anthropic/Google adapters send their
    key in a dedicated header, where an empty value is legal and comes back as
    a 401 classified with full evidence.
    """
    if not options.api_key:
        supplied = {key.lower() for key in (options.extra_headers or {})}
        if "authorization" not in supplied:
            provider = getattr(model, "provider", "") or ""
            model_id = getattr(model, "id", "") or ""
            raise MissingApiKeyError(
                f"no API key for {provider}/{model_id} "
                "(set it in the app's model settings)"
            )
        return ""
    return f"Bearer {options.api_key}"


@dataclass
class StreamOptions:
    """Per-call options for one streaming completion request.

    ``thinking`` is the user-level reasoning setting ("off"/"low"/
    "medium"/"high"); the request side translates it into each dialect's
    ``thinking`` block / bare ``reasoning_effort``. ``abort`` is the
    cooperative cancellation token shared with the loop and transport.
    """

    api_key: str = ""
    thinking: str | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    session_id: str | None = None
    extra_headers: dict | None = None
    abort: AbortToken | None = None
