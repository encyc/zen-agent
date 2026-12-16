"""Base channel adapter skeleton, HTTP/retry helpers, and adapter factory."""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from zenagent.bot.protocol import (
    ChannelAdapter,
    ChannelCapabilities,
    ChannelHealth,
    ChannelHealthStatus,
    DeliveryReceipt,
    InboundEnvelope,
    InteractionCallback,
    OutboundEnvelope,
)
from zenagent.bot.secrets import SecretResolutionError, SecretResolver
from zenagent.bot.spec import ChannelBindingSpec

ChannelConfig = ChannelBindingSpec
MessageCallback = Callable[[InboundEnvelope], Awaitable[None]]
InteractionHandler = Callable[[InteractionCallback], Awaitable[None]]
ChannelAdapterFactory = Callable[..., ChannelAdapter]

_BOT_INSTALL_HINT = "pip install 'zenagent-py[bot]'"

_ADAPTER_REGISTRY: dict[str, ChannelAdapterFactory] = {}
_BUILTIN_CHANNEL_MODULES: dict[str, str] = {
    "feishu": "zenagent.bot.channels.feishu",
    "dingtalk": "zenagent.bot.channels.dingtalk",
    "web": "zenagent.bot.channels.web",
    "mock": "zenagent.bot.channels.web",
}


class ChannelAdapterError(RuntimeError):
    """Base error raised by channel adapters."""


class OptionalDependencyError(ChannelAdapterError):
    """Raised when an optional channel SDK is missing at runtime."""


def parse_retry_after(
    headers: Mapping[str, str] | None,
    *,
    default: float | None = None,
) -> float | None:
    """Parse an HTTP ``Retry-After`` header into non-negative seconds."""
    if not headers:
        return default
    raw: str | None = None
    for k, v in headers.items():
        if k.lower() == "retry-after":
            raw = v.strip()
            break
    if not raw:
        return default
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        delta = (dt - datetime.now(UTC)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError):
        return default


def classify_http_status(
    status_code: int,
    *,
    headers: Mapping[str, str] | None = None,
    body: str = "",
    message_id: str | None = None,
) -> DeliveryReceipt:
    """Map an HTTP status code to a normalized :class:`DeliveryReceipt`."""
    if 200 <= status_code < 300:
        return DeliveryReceipt(status="ok", message_id=message_id)
    detail = f"HTTP {status_code}: {body[:240]}".rstrip(": ")
    if status_code == 429:
        retry_after = parse_retry_after(headers, default=1.0)
        return DeliveryReceipt(
            status="rate_limited",
            retry_after_sec=retry_after,
            error=detail,
        )
    if 400 <= status_code < 500:
        return DeliveryReceipt(status="permanent_error", error=detail)
    return DeliveryReceipt(status="transient", error=detail)


def classify_httpx_error(exc: Exception) -> DeliveryReceipt:
    """Classify an ``httpx`` transport exception into a :class:`DeliveryReceipt`."""
    if isinstance(exc, httpx.TimeoutException):
        return DeliveryReceipt(status="uncertain", error=f"timeout: {exc}")
    if isinstance(exc, httpx.TransportError):
        return DeliveryReceipt(status="transient", error=f"transport error: {exc}")
    return DeliveryReceipt(status="transient", error=str(exc))


def chunk_text(text: str, max_chars: int) -> list[str]:
    """Split ``text`` into chunks of at most ``max_chars`` characters."""
    if max_chars <= 0:
        raise ValueError("max_chars must be > 0")
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    remaining = text
    while len(remaining) > max_chars:
        window = remaining[:max_chars]
        split_at = window.rfind("\n")
        if split_at < max_chars // 2:
            split_at = window.rfind(" ")
        if split_at < max_chars // 2:
            split_at = max_chars
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def resolve_channel_credentials(
    credentials_ref: str,
    secret_resolver: SecretResolver | None,
) -> dict[str, str]:
    """Resolve a channel's ``credentials_ref`` into a key-value dict."""
    ref = credentials_ref.strip()
    if not ref:
        return {}
    resolver = secret_resolver if secret_resolver is not None else SecretResolver()
    try:
        return resolver.resolve_dict(ref)
    except SecretResolutionError:
        raw = resolver.resolve(ref)
        return {"token": raw}


def require_optional_dependency(module_name: str, feature: str) -> Any:
    """Lazily import an optional ``[bot]`` dependency or raise a clear install hint."""
    try:
        return importlib.import_module(module_name)
    except ImportError as exc:
        raise OptionalDependencyError(
            f"{feature} requires optional dependency {module_name!r}; "
            f"install it with `{_BOT_INSTALL_HINT}`"
        ) from exc


class BaseChannelAdapter:
    """Shared skeleton implementing the :class:`ChannelAdapter` contract."""

    def __init__(
        self,
        *,
        channel_type: str,
        account_id: str,
        capabilities: ChannelCapabilities,
        secret_resolver: SecretResolver | None = None,
        credentials_ref: str = "",
    ) -> None:
        self.channel_type = channel_type
        self.account_id = account_id
        self.capabilities = capabilities
        self._secret_resolver = secret_resolver if secret_resolver is not None else SecretResolver()
        self._credentials_ref = credentials_ref
        self._status: ChannelHealthStatus = "disconnected"
        self._detail: str = ""
        self._connected_since: datetime | None = None
        self._last_event_at: datetime | None = None
        self._on_message: MessageCallback | None = None
        self._on_interaction: InteractionHandler | None = None
        self._started: bool = False

    def set_health(self, status: ChannelHealthStatus, detail: str = "") -> None:
        """Update adapter health status and connection timestamp."""
        self._status = status
        self._detail = detail
        if status == "healthy" and self._connected_since is None:
            self._connected_since = datetime.now(UTC)
        elif status == "disconnected":
            self._connected_since = None

    def touch_event(self) -> None:
        """Record the timestamp of the most recent inbound event."""
        self._last_event_at = datetime.now(UTC)

    def resolve_credentials(self) -> dict[str, str]:
        """Resolve this adapter's credentials via its :class:`SecretResolver`."""
        return resolve_channel_credentials(self._credentials_ref, self._secret_resolver)

    async def start(
        self,
        on_message: MessageCallback,
        on_interaction: InteractionHandler,
    ) -> None:
        """Register inbound callbacks and start the underlying transport."""
        self._on_message = on_message
        self._on_interaction = on_interaction
        await self._start_transport()
        self._started = True
        if self._status == "disconnected":
            self.set_health("healthy")

    async def stop(self) -> None:
        """Stop the underlying transport and mark the adapter disconnected."""
        try:
            await self._stop_transport()
        finally:
            self._started = False
            self.set_health("disconnected")

    async def health(self) -> ChannelHealth:
        """Return a point-in-time :class:`ChannelHealth` snapshot."""
        return ChannelHealth(
            status=self._status,
            detail=self._detail,
            connected_since=self._connected_since,
            last_event_at=self._last_event_at,
        )

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        """Deliver an outbound envelope (must be overridden by subclasses)."""
        raise NotImplementedError(f"{type(self).__name__}.send() is not implemented")

    async def emit_message(self, envelope: InboundEnvelope) -> None:
        """Dispatch a normalized inbound message to the registered handler."""
        self.touch_event()
        if self._on_message is not None:
            await self._on_message(envelope)

    async def emit_interaction(self, callback: InteractionCallback) -> None:
        """Dispatch a normalized interaction callback to the registered handler."""
        self.touch_event()
        if self._on_interaction is not None:
            await self._on_interaction(callback)

    async def _start_transport(self) -> None:
        """Subclass hook to start any background listener or client."""

    async def _stop_transport(self) -> None:
        """Subclass hook to release transport resources."""


def register_channel_adapter(channel_type: str, factory: ChannelAdapterFactory) -> None:
    """Register a channel adapter factory for ``channel_type``."""
    _ADAPTER_REGISTRY[channel_type] = factory


def create_channel_adapter(
    channel_cfg: ChannelConfig,
    secret_resolver: SecretResolver | None = None,
    **kwargs: Any,
) -> ChannelAdapter:
    """Instantiate a :class:`ChannelAdapter` for ``channel_cfg.type``."""
    ctype = channel_cfg.type
    if ctype not in _ADAPTER_REGISTRY:
        module_name = _BUILTIN_CHANNEL_MODULES.get(ctype)
        if module_name is not None:
            importlib.import_module(module_name)
    factory = _ADAPTER_REGISTRY.get(ctype)
    if factory is None:
        supported = ", ".join(sorted(set(_ADAPTER_REGISTRY) | set(_BUILTIN_CHANNEL_MODULES)))
        raise ValueError(
            f"unsupported channel type {ctype!r}; supported types: {supported}"
        )
    resolver = secret_resolver if secret_resolver is not None else SecretResolver()
    return factory(channel_cfg, resolver, **kwargs)


__all__ = [
    "BaseChannelAdapter",
    "ChannelAdapterError",
    "ChannelAdapterFactory",
    "ChannelConfig",
    "InteractionHandler",
    "MessageCallback",
    "OptionalDependencyError",
    "chunk_text",
    "classify_http_status",
    "classify_httpx_error",
    "create_channel_adapter",
    "parse_retry_after",
    "register_channel_adapter",
    "require_optional_dependency",
    "resolve_channel_credentials",
]
