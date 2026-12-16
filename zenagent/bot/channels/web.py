"""Mock and lightweight local Web/SSE channel adapters for testing and local debugging."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

from zenagent.bot.channels.base import (
    BaseChannelAdapter,
    ChannelConfig,
    register_channel_adapter,
    require_optional_dependency,
)
from zenagent.bot.protocol import (
    ChannelCapabilities,
    ChannelType,
    ChatType,
    ContentBlock,
    DeliveryReceipt,
    ExternalSender,
    InboundEnvelope,
    InteractionActionType,
    InteractionCallback,
    OutboundEnvelope,
    RichCardIR,
    TextBlock,
)
from zenagent.bot.secrets import SecretResolver

MOCK_CAPABILITIES = ChannelCapabilities(
    supports_streaming_card=True,
    supports_edit_message=True,
    supports_threads=True,
    supports_interactive_cards=True,
    supports_attachments=True,
    supports_reactions=True,
    max_message_chars=16000,
    min_edit_interval_ms=0,
)

WEB_CAPABILITIES = ChannelCapabilities(
    supports_streaming_card=True,
    supports_edit_message=True,
    supports_threads=True,
    supports_interactive_cards=True,
    supports_attachments=True,
    supports_reactions=True,
    max_message_chars=65536,
    min_edit_interval_ms=0,
)


def _serialize_card(card: RichCardIR) -> dict[str, Any]:
    return {
        "title": card.title,
        "status_badge": card.status_badge,
        "sections": [
            {
                "kind": s.kind,
                "content": s.content,
                "fields": [list(pair) for pair in s.fields],
                "items": list(s.items),
            }
            for s in card.sections
        ],
        "actions": [
            {
                "action_id": b.action_id,
                "label": b.label,
                "style": b.style,
                "payload": dict(b.payload),
            }
            for b in card.actions
        ],
        "trace_id": card.trace_id,
        "usage_hint": card.usage_hint,
        "markdown": card.to_markdown(),
    }


def _serialize_outbound(envelope: OutboundEnvelope, message_id: str) -> dict[str, Any]:
    return {
        "event": f"outbound.{envelope.mode}",
        "message_id": message_id,
        "mode": envelope.mode,
        "target": envelope.target.to_dict(),
        "text": envelope.text,
        "card": _serialize_card(envelope.card) if envelope.card is not None else None,
        "idempotency_key": envelope.idempotency_key,
    }


class MockChannelAdapter(BaseChannelAdapter):
    """In-memory mock adapter for ``zen bot test --channel mock`` and integration tests."""

    def __init__(
        self,
        channel_cfg: ChannelConfig | None = None,
        secret_resolver: SecretResolver | None = None,
        *,
        account_id: str | None = None,
        channel_type: ChannelType = "mock",
        simulate_rate_limit_count: int = 0,
        retry_after_sec: float = 1.0,
    ) -> None:
        resolved_type: str = channel_cfg.type if channel_cfg is not None else channel_type
        resolved_account = (
            account_id
            if account_id is not None
            else (channel_cfg.id if channel_cfg is not None else "mock-default")
        )
        super().__init__(
            channel_type=resolved_type,
            account_id=resolved_account,
            capabilities=MOCK_CAPABILITIES,
            secret_resolver=secret_resolver,
            credentials_ref=channel_cfg.credentials_ref if channel_cfg is not None else "",
        )
        self._simulate_rate_limit_remaining = max(0, int(simulate_rate_limit_count))
        self._retry_after_sec = float(retry_after_sec)
        self._msg_seq = 0
        self.sent: list[OutboundEnvelope] = []
        self.message_history: dict[str, list[OutboundEnvelope]] = {}

    def set_rate_limit_simulation(self, count: int, *, retry_after_sec: float = 1.0) -> None:
        """Configure the next ``count`` outbound sends to return ``rate_limited``."""
        self._simulate_rate_limit_remaining = max(0, int(count))
        self._retry_after_sec = float(retry_after_sec)

    def reset(self) -> None:
        """Clear recorded outbound messages and reset sequence counters."""
        self.sent.clear()
        self.message_history.clear()
        self._msg_seq = 0
        self._simulate_rate_limit_remaining = 0

    def latest_for_message(self, message_id: str) -> OutboundEnvelope | None:
        """Return the most recent outbound envelope recorded for ``message_id``."""
        hist = self.message_history.get(message_id)
        return hist[-1] if hist else None

    async def inject_message(
        self,
        text: str = "",
        *,
        sender_uid: str = "u_mock",
        sender_name: str = "Mock User",
        chat_id: str = "mock_chat",
        chat_type: ChatType = "group",
        thread_id: str | None = None,
        reply_to_id: str | None = None,
        mentions: list[str] | None = None,
        content_blocks: list[ContentBlock] | None = None,
        event_id: str | None = None,
        message_id: str | None = None,
        raw_metadata: dict[str, Any] | None = None,
    ) -> InboundEnvelope:
        """Simulate an inbound user message and trigger the registered ``on_message`` handler."""
        blocks: list[ContentBlock] = (
            list(content_blocks)
            if content_blocks is not None
            else ([TextBlock(text=text)] if text else [])
        )
        msg_id = message_id or f"mock_in_{uuid.uuid4().hex[:10]}"
        evt_id = event_id or msg_id
        envelope = InboundEnvelope(
            event_id=evt_id,
            channel_type=cast(ChannelType, self.channel_type),
            account_id=self.account_id,
            chat_type=chat_type,
            chat_id=chat_id,
            sender=ExternalSender(platform_uid=sender_uid, display_name=sender_name),
            thread_id=thread_id,
            message_id=msg_id,
            reply_to_id=reply_to_id,
            mentions=list(mentions) if mentions else [],
            content_blocks=blocks,
            raw_metadata=dict(raw_metadata) if raw_metadata else {},
        )
        await self.emit_message(envelope)
        return envelope

    async def inject_interaction(
        self,
        action_type: InteractionActionType,
        *,
        ticket_id: str = "",
        nonce: str = "",
        actor_uid: str = "u_admin",
        actor_name: str = "Admin",
        chat_id: str = "mock_chat",
        message_id: str = "",
        callback_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> InteractionCallback:
        """Simulate an interactive card button click and trigger ``on_interaction``."""
        cb_id = callback_id or f"mock_cb_{uuid.uuid4().hex[:10]}"
        callback = InteractionCallback(
            callback_id=cb_id,
            channel_type=cast(ChannelType, self.channel_type),
            account_id=self.account_id,
            chat_id=chat_id,
            message_id=message_id,
            actor=ExternalSender(platform_uid=actor_uid, display_name=actor_name),
            action_type=action_type,
            ticket_id=ticket_id,
            nonce=nonce,
            payload=dict(payload) if payload else {},
        )
        await self.emit_interaction(callback)
        return callback

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        """Record an outbound envelope or simulate a 429 rate-limit receipt."""
        if self._simulate_rate_limit_remaining > 0:
            self._simulate_rate_limit_remaining -= 1
            return DeliveryReceipt(
                status="rate_limited",
                retry_after_sec=self._retry_after_sec,
                error="simulated 429 rate limit",
            )

        if envelope.mode in {"update", "delete"}:
            if not envelope.target_message_id:
                return DeliveryReceipt(
                    status="permanent_error",
                    error=f"{envelope.mode} mode requires target_message_id",
                )
            msg_id = envelope.target_message_id
        else:
            self._msg_seq += 1
            msg_id = envelope.target_message_id or f"mock_msg_{self._msg_seq}"

        self.sent.append(envelope)
        self.message_history.setdefault(msg_id, []).append(envelope)
        return DeliveryReceipt(status="ok", message_id=msg_id)


class WebChannelAdapter(BaseChannelAdapter):
    """Lightweight local Web / SSE channel adapter with in-memory event fanout."""

    def __init__(
        self,
        channel_cfg: ChannelConfig | None = None,
        secret_resolver: SecretResolver | None = None,
        *,
        account_id: str | None = None,
        enable_http: bool = False,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        resolved_account = (
            account_id
            if account_id is not None
            else (channel_cfg.id if channel_cfg is not None else "web-local")
        )
        super().__init__(
            channel_type="web",
            account_id=resolved_account,
            capabilities=WEB_CAPABILITIES,
            secret_resolver=secret_resolver,
            credentials_ref=channel_cfg.credentials_ref if channel_cfg is not None else "",
        )
        self._enable_http = enable_http
        self._host = host
        self._port = port
        self._msg_seq = 0
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._http_runner: Any = None
        self.sent: list[OutboundEnvelope] = []
        self.message_history: dict[str, list[OutboundEnvelope]] = {}

    def subscribe_events(self, *, maxsize: int = 256) -> asyncio.Queue[dict[str, Any]]:
        """Subscribe a queue to receive outbound web/SSE event dicts."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        self._subscribers.add(queue)
        return queue

    def unsubscribe_events(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove a previously subscribed event queue."""
        self._subscribers.discard(queue)

    async def iter_sse_events(
        self,
        queue: asyncio.Queue[dict[str, Any]],
    ) -> AsyncIterator[str]:
        """Yield Server-Sent Events formatted payloads from a subscriber queue."""
        while True:
            event = await queue.get()
            event_name = str(event.get("event", "message"))
            data = json.dumps(event, ensure_ascii=False)
            yield f"event: {event_name}\ndata: {data}\n\n"

    async def submit_message(
        self,
        text: str,
        *,
        sender_uid: str = "web_user",
        sender_name: str = "Web User",
        chat_id: str = "web_default",
        chat_type: ChatType = "dm",
        thread_id: str | None = None,
        mentions: list[str] | None = None,
    ) -> InboundEnvelope:
        """Accept a message from the local Web UI / bridge and dispatch it."""
        msg_id = f"web_in_{uuid.uuid4().hex[:10]}"
        envelope = InboundEnvelope(
            event_id=msg_id,
            channel_type="web",
            account_id=self.account_id,
            chat_type=chat_type,
            chat_id=chat_id,
            sender=ExternalSender(platform_uid=sender_uid, display_name=sender_name),
            thread_id=thread_id,
            message_id=msg_id,
            mentions=list(mentions) if mentions else [],
            content_blocks=[TextBlock(text=text)] if text else [],
        )
        await self.emit_message(envelope)
        return envelope

    async def submit_interaction(
        self,
        action_type: InteractionActionType,
        *,
        ticket_id: str = "",
        nonce: str = "",
        actor_uid: str = "web_user",
        actor_name: str = "Web User",
        chat_id: str = "web_default",
        message_id: str = "",
        payload: dict[str, Any] | None = None,
    ) -> InteractionCallback:
        """Accept an interactive card action from the local Web UI and dispatch it."""
        cb_id = f"web_cb_{uuid.uuid4().hex[:10]}"
        callback = InteractionCallback(
            callback_id=cb_id,
            channel_type="web",
            account_id=self.account_id,
            chat_id=chat_id,
            message_id=message_id,
            actor=ExternalSender(platform_uid=actor_uid, display_name=actor_name),
            action_type=action_type,
            ticket_id=ticket_id,
            nonce=nonce,
            payload=dict(payload) if payload else {},
        )
        await self.emit_interaction(callback)
        return callback

    async def _start_transport(self) -> None:
        if not self._enable_http:
            self.set_health("healthy", "web in-memory bridge active")
            return
        aiohttp = require_optional_dependency("aiohttp", "WebChannelAdapter HTTP/SSE server")
        web = aiohttp.web
        app = web.Application()

        async def _sse_handler(request: Any) -> Any:
            resp = web.StreamResponse(
                status=200,
                headers={
                    "Content-Type": "text/event-stream",
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                },
            )
            await resp.prepare(request)
            queue = self.subscribe_events()
            try:
                async for chunk in self.iter_sse_events(queue):
                    await resp.write(chunk.encode("utf-8"))
            finally:
                self.unsubscribe_events(queue)
            return resp

        async def _post_message(request: Any) -> Any:
            data = await request.json()
            env = await self.submit_message(
                str(data.get("text", "")),
                sender_uid=str(data.get("sender_uid", "web_user")),
                sender_name=str(data.get("sender_name", "Web User")),
                chat_id=str(data.get("chat_id", "web_default")),
                chat_type=cast(ChatType, data.get("chat_type", "dm")),
            )
            return web.json_response({"ok": True, "message_id": env.message_id})

        app.router.add_get("/events", _sse_handler)
        app.router.add_post("/messages", _post_message)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, self._host, self._port)
        await site.start()
        self._http_runner = runner
        self.set_health("healthy", f"web http listening on {self._host}:{self._port}")

    async def _stop_transport(self) -> None:
        if self._http_runner is not None:
            await self._http_runner.cleanup()
            self._http_runner = None
        self._subscribers.clear()

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        """Record an outbound message and fan out its JSON event to all SSE subscribers."""
        if envelope.mode in {"update", "delete"}:
            if not envelope.target_message_id:
                return DeliveryReceipt(
                    status="permanent_error",
                    error=f"{envelope.mode} mode requires target_message_id",
                )
            msg_id = envelope.target_message_id
        else:
            self._msg_seq += 1
            msg_id = envelope.target_message_id or f"web_msg_{self._msg_seq}"

        self.sent.append(envelope)
        self.message_history.setdefault(msg_id, []).append(envelope)
        event = _serialize_outbound(envelope, msg_id)
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(event)
        return DeliveryReceipt(status="ok", message_id=msg_id)


def _mock_factory(
    channel_cfg: ChannelConfig,
    secret_resolver: SecretResolver,
    **kwargs: Any,
) -> MockChannelAdapter:
    return MockChannelAdapter(channel_cfg, secret_resolver, **kwargs)


def _web_factory(
    channel_cfg: ChannelConfig,
    secret_resolver: SecretResolver,
    **kwargs: Any,
) -> WebChannelAdapter:
    return WebChannelAdapter(channel_cfg, secret_resolver, **kwargs)


register_channel_adapter("mock", _mock_factory)
register_channel_adapter("web", _web_factory)

__all__ = [
    "MOCK_CAPABILITIES",
    "WEB_CAPABILITIES",
    "MockChannelAdapter",
    "WebChannelAdapter",
]
