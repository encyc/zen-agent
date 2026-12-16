"""Feishu (Lark) Channel Adapter: WebSocket inbound, CardKit outbound, callbacks."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, cast

import httpx

from zenagent.bot.channels.base import (
    BaseChannelAdapter,
    ChannelConfig,
    classify_http_status,
    classify_httpx_error,
    register_channel_adapter,
    require_optional_dependency,
)
from zenagent.bot.protocol import (
    CardButton,
    ChannelCapabilities,
    ChatType,
    ContentBlock,
    DeliveryReceipt,
    ExternalSender,
    FileBlock,
    ImageBlock,
    InboundEnvelope,
    InteractionActionType,
    InteractionCallback,
    OutboundEnvelope,
    RichCardIR,
    TextBlock,
)
from zenagent.bot.secrets import SecretResolutionError, SecretResolver

DEFAULT_FEISHU_API_BASE = "https://open.feishu.cn"

FEISHU_CAPABILITIES = ChannelCapabilities(
    supports_streaming_card=True,
    supports_edit_message=True,
    supports_threads=True,
    supports_interactive_cards=True,
    supports_attachments=True,
    supports_reactions=True,
    max_message_chars=4000,
    min_edit_interval_ms=400,
)

_VALID_INTERACTION_ACTIONS: frozenset[str] = frozenset(
    {
        "approval.allow",
        "approval.always",
        "approval.deny",
        "ask.answer",
        "run.cancel",
    }
)

_BADGE_TEMPLATES: dict[str, str] = {
    "running": "blue",
    "thinking": "blue",
    "streaming": "blue",
    "pending": "orange",
    "approval": "orange",
    "waiting": "orange",
    "done": "green",
    "completed": "green",
    "approved": "green",
    "ok": "green",
    "error": "red",
    "failed": "red",
    "denied": "red",
    "expired": "red",
}

_FEISHU_RATE_LIMIT_CODES = frozenset({99991400, 99991401, 230020})


def _header_template(status_badge: str) -> str:
    key = status_badge.strip().lower()
    for token, color in _BADGE_TEMPLATES.items():
        if token in key:
            return color
    return "blue"


def _render_button(btn: CardButton) -> dict[str, Any]:
    value = dict(btn.payload)
    value.setdefault("action_id", btn.action_id)
    return {
        "tag": "button",
        "type": btn.style,
        "text": {"tag": "plain_text", "content": btn.label},
        "value": value,
    }


def render_feishu_card(card: RichCardIR) -> dict[str, Any]:
    """Render a :class:`RichCardIR` into a Feishu CardKit / Interactive Card dict."""
    header: dict[str, Any] = {
        "title": {"tag": "plain_text", "content": card.title},
        "template": _header_template(card.status_badge),
    }
    if card.status_badge:
        header["text_tag_list"] = [
            {
                "tag": "text_tag",
                "text": {"tag": "plain_text", "content": card.status_badge},
                "color": _header_template(card.status_badge),
            }
        ]

    elements: list[dict[str, Any]] = []
    for section in card.sections:
        if section.kind == "markdown" and section.content:
            elements.append({"tag": "markdown", "content": section.content})
        elif section.kind == "fields" and section.fields:
            lines = [f"**{k}**: {v}" for k, v in section.fields]
            elements.append({"tag": "markdown", "content": "\n".join(lines)})
        elif section.kind == "tool_progress_list" and section.items:
            lines = []
            for item in section.items:
                name = str(item.get("name", "tool"))
                status = str(item.get("status", ""))
                detail = str(item.get("detail", ""))
                line = f"- `{name}`: {status}" if status else f"- `{name}`"
                if detail:
                    line = f"{line} ({detail})"
                lines.append(line)
            elements.append({"tag": "markdown", "content": "\n".join(lines)})

    if card.actions:
        elements.append(
            {
                "tag": "action",
                "actions": [_render_button(btn) for btn in card.actions],
            }
        )

    footer_parts = [
        p
        for p in (f"trace:{card.trace_id}" if card.trace_id else "", card.usage_hint)
        if p
    ]
    if footer_parts:
        elements.append(
            {
                "tag": "note",
                "elements": [
                    {"tag": "plain_text", "content": " | ".join(footer_parts)}
                ],
            }
        )

    return {
        "schema": "2.0",
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": header,
        "body": {"elements": elements},
    }


def _parse_json_content(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            return {"text": raw}
    return {}


def _extract_content_blocks(msg_type: str, raw_content: Any) -> list[ContentBlock]:
    data = _parse_json_content(raw_content)
    if msg_type == "text":
        text = str(data.get("text", "")).strip()
        return [TextBlock(text=text)] if text else []
    if msg_type == "image":
        image_key = str(data.get("image_key", ""))
        url = f"feishu://image/{image_key}" if image_key else None
        return [ImageBlock(url=url, alt=image_key)]
    if msg_type == "file":
        file_key = str(data.get("file_key", ""))
        file_name = str(data.get("file_name", file_key or "attachment"))
        url = f"feishu://file/{file_key}" if file_key else None
        return [FileBlock(name=file_name, url=url)]
    if msg_type == "post":
        blocks: list[ContentBlock] = []
        title = str(data.get("title", "")).strip()
        if title:
            blocks.append(TextBlock(text=title))
        for row in data.get("content", []) or []:
            if not isinstance(row, list):
                continue
            parts: list[str] = []
            for elem in row:
                if not isinstance(elem, Mapping):
                    continue
                tag = elem.get("tag")
                if tag in {"text", "a"} and elem.get("text"):
                    parts.append(str(elem["text"]))
                elif tag == "at" and elem.get("user_name"):
                    parts.append(f"@{elem['user_name']}")
                elif tag == "img" and elem.get("image_key"):
                    key = str(elem["image_key"])
                    blocks.append(ImageBlock(url=f"feishu://image/{key}", alt=key))
            if parts:
                blocks.append(TextBlock(text="".join(parts)))
        return blocks
    fallback = str(data.get("text") or raw_content or "").strip()
    return [TextBlock(text=fallback)] if fallback else []


def _parse_timestamp_ms(raw: Any) -> datetime:
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(float(raw) / 1000.0, tz=UTC)
    if isinstance(raw, str) and raw.strip():
        try:
            return datetime.fromtimestamp(float(raw) / 1000.0, tz=UTC)
        except ValueError:
            pass
    return datetime.now(UTC)


def _as_map(val: Any) -> Mapping[str, Any]:
    return val if isinstance(val, Mapping) else {}


def normalize_feishu_message_event(
    raw_event: Mapping[str, Any],
    *,
    account_id: str,
) -> InboundEnvelope:
    """Normalize a Feishu ``im.message.receive_v1`` payload to :class:`InboundEnvelope`."""
    header = _as_map(raw_event.get("header"))
    event = _as_map(raw_event.get("event")) or raw_event
    message = _as_map(event.get("message"))
    sender = _as_map(event.get("sender"))
    sender_id = _as_map(sender.get("sender_id"))

    message_id = str(message.get("message_id", ""))
    event_id = str(header.get("event_id") or message_id)
    chat_id = str(message.get("chat_id", ""))
    raw_chat_type = str(message.get("chat_type", "group")).lower()
    thread_id = message.get("thread_id") or message.get("root_id") or None
    reply_to_id = message.get("parent_id") or None

    chat_type: ChatType
    if raw_chat_type in {"p2p", "dm", "private"}:
        chat_type = "dm"
    elif thread_id:
        chat_type = "thread"
    else:
        chat_type = "group"

    mentions: list[str] = []
    for m in message.get("mentions", []) or []:
        if not isinstance(m, Mapping):
            continue
        m_id = _as_map(m.get("id"))
        label = m.get("name") or m_id.get("open_id") or m_id.get("user_id") or m.get("key")
        if label:
            mentions.append(str(label))

    platform_uid = str(
        sender_id.get("open_id")
        or sender_id.get("user_id")
        or sender_id.get("union_id")
        or sender.get("open_id")
        or ""
    )
    tenant_uid = header.get("tenant_key") or sender.get("tenant_key")
    ext_sender = ExternalSender(
        platform_uid=platform_uid,
        display_name=str(sender.get("name", "")),
        is_bot=str(sender.get("sender_type", "")).lower() == "app",
        tenant_uid=str(tenant_uid) if tenant_uid else None,
    )

    msg_type = str(message.get("message_type", "text"))
    blocks = _extract_content_blocks(msg_type, message.get("content"))

    return InboundEnvelope(
        event_id=event_id,
        channel_type="feishu",
        account_id=account_id,
        chat_type=chat_type,
        chat_id=chat_id,
        sender=ext_sender,
        thread_id=str(thread_id) if thread_id else None,
        message_id=message_id,
        reply_to_id=str(reply_to_id) if reply_to_id else None,
        mentions=mentions,
        content_blocks=blocks,
        received_at=_parse_timestamp_ms(message.get("create_time")),
        raw_metadata={
            "message_type": msg_type,
            "chat_type": raw_chat_type,
            "tenant_key": tenant_uid,
            "root_id": message.get("root_id"),
            "parent_id": reply_to_id,
        },
    )


def normalize_feishu_card_action(
    raw_event: Mapping[str, Any],
    *,
    account_id: str,
) -> InteractionCallback:
    """Normalize a Feishu interactive card button callback to :class:`InteractionCallback`."""
    header = _as_map(raw_event.get("header"))
    event = _as_map(raw_event.get("event")) or raw_event
    operator = _as_map(event.get("operator"))
    context = _as_map(event.get("context"))
    action = _as_map(event.get("action"))
    raw_value = action.get("value")
    value: dict[str, Any] = dict(raw_value) if isinstance(raw_value, Mapping) else {}

    raw_action_type = str(
        value.get("action_type") or value.get("action_id") or "approval.deny"
    )
    if raw_action_type not in _VALID_INTERACTION_ACTIONS:
        raise ValueError(f"unsupported Feishu card action_type: {raw_action_type!r}")
    action_type = cast(InteractionActionType, raw_action_type)

    platform_uid = str(
        operator.get("open_id")
        or operator.get("user_id")
        or event.get("open_id")
        or ""
    )
    tenant_uid = header.get("tenant_key") or operator.get("tenant_key")
    actor = ExternalSender(
        platform_uid=platform_uid,
        display_name=str(operator.get("name", "")),
        is_bot=False,
        tenant_uid=str(tenant_uid) if tenant_uid else None,
    )

    chat_id = str(context.get("open_chat_id") or event.get("open_chat_id") or "")
    message_id = str(context.get("open_message_id") or event.get("open_message_id") or "")
    callback_id = str(
        header.get("event_id")
        or event.get("token")
        or f"{message_id}:{value.get('nonce', '')}"
    )

    return InteractionCallback(
        callback_id=callback_id,
        channel_type="feishu",
        account_id=account_id,
        chat_id=chat_id,
        message_id=message_id,
        actor=actor,
        action_type=action_type,
        ticket_id=str(value.get("ticket_id", "")),
        nonce=str(value.get("nonce", "")),
        payload=value,
    )


class FeishuChannelAdapter(BaseChannelAdapter):
    """Feishu channel adapter using lazy ``lark-oapi`` WS inbound and HTTP CardKit outbound."""

    def __init__(
        self,
        channel_cfg: ChannelConfig,
        secret_resolver: SecretResolver | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
        ws_driver: Any = None,
        api_base_url: str = DEFAULT_FEISHU_API_BASE,
        receive_id_type: str = "chat_id",
        tenant_access_token: str | None = None,
    ) -> None:
        super().__init__(
            channel_type="feishu",
            account_id=channel_cfg.id,
            capabilities=FEISHU_CAPABILITIES,
            secret_resolver=secret_resolver,
            credentials_ref=channel_cfg.credentials_ref,
        )
        self._channel_cfg = channel_cfg
        self._http_client = http_client
        self._owns_http_client = http_client is None
        self._ws_driver = ws_driver
        self._ws_task: asyncio.Task[Any] | None = None
        self._api_base_url = api_base_url.rstrip("/")
        self._receive_id_type = receive_id_type
        self._cached_token: str | None = tenant_access_token
        self._token_expires_at: float = float("inf") if tenant_access_token else 0.0

    def _client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=15.0)
            self._owns_http_client = True
        return self._http_client

    async def handle_message_event(self, raw_event: Mapping[str, Any]) -> InboundEnvelope:
        """Normalize and dispatch a raw Feishu message event."""
        envelope = normalize_feishu_message_event(raw_event, account_id=self.account_id)
        await self.emit_message(envelope)
        return envelope

    async def handle_card_action(self, raw_event: Mapping[str, Any]) -> InteractionCallback:
        """Normalize and dispatch a raw Feishu interactive card callback."""
        callback = normalize_feishu_card_action(raw_event, account_id=self.account_id)
        await self.emit_interaction(callback)
        return callback

    async def _start_transport(self) -> None:
        if self._ws_driver is not None:
            start_fn = getattr(self._ws_driver, "start", None)
            if callable(start_fn):
                res = start_fn(self.handle_message_event, self.handle_card_action)
                if asyncio.iscoroutine(res):
                    await res
            self.set_health("healthy", "custom ws driver connected")
            return

        if self._channel_cfg.transport != "websocket":
            self.set_health("healthy", f"transport={self._channel_cfg.transport}")
            return

        lark = require_optional_dependency("lark_oapi", "Feishu WebSocket transport")
        creds = self.resolve_credentials()
        app_id = creds.get("app_id", "")
        app_secret = creds.get("app_secret", "")
        if not app_id or not app_secret:
            raise ValueError("Feishu credentials require 'app_id' and 'app_secret'")

        loop = asyncio.get_running_loop()

        def _on_im_message(data: Any) -> None:
            raw = json.loads(lark.JSON.marshal(data))
            asyncio.run_coroutine_threadsafe(self.handle_message_event(raw), loop)

        def _on_card_action(data: Any) -> None:
            raw = json.loads(lark.JSON.marshal(data))
            asyncio.run_coroutine_threadsafe(self.handle_card_action(raw), loop)

        handler = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(_on_im_message)
            .register_p2_card_action_trigger(_on_card_action)
            .build()
        )
        ws_client = lark.ws.Client(app_id, app_secret, event_handler=handler)
        self._ws_driver = ws_client
        self._ws_task = asyncio.create_task(asyncio.to_thread(ws_client.start))
        self.set_health("healthy", "feishu ws started")

    async def _stop_transport(self) -> None:
        if self._ws_driver is not None:
            stop_fn = getattr(self._ws_driver, "stop", None)
            if callable(stop_fn):
                res = stop_fn()
                if asyncio.iscoroutine(res):
                    await res
        if self._ws_task is not None and not self._ws_task.done():
            self._ws_task.cancel()
            try:
                await self._ws_task
            except asyncio.CancelledError:
                pass
        self._ws_task = None
        if self._owns_http_client and self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    async def _get_tenant_access_token(self) -> str:
        now = time.monotonic()
        if self._cached_token and now < self._token_expires_at - 60:
            return self._cached_token
        creds = self.resolve_credentials()
        if creds.get("tenant_access_token"):
            self._cached_token = creds["tenant_access_token"]
            self._token_expires_at = now + 3600
            return self._cached_token
        app_id = creds.get("app_id", "")
        app_secret = creds.get("app_secret", "")
        if not app_id or not app_secret:
            raise ValueError("Feishu credentials require 'app_id' and 'app_secret'")
        resp = await self._client().post(
            f"{self._api_base_url}/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
        )
        resp.raise_for_status()
        data = resp.json()
        token = str(data.get("tenant_access_token", ""))
        if not token:
            raise ValueError(f"Feishu token response missing tenant_access_token: {data}")
        expire = float(data.get("expire", 7200))
        self._cached_token = token
        self._token_expires_at = now + expire
        return token

    def _build_message_payload(self, envelope: OutboundEnvelope) -> tuple[str, str]:
        if envelope.card is not None:
            card_json = render_feishu_card(envelope.card)
            return "interactive", json.dumps(card_json, ensure_ascii=False)
        text = envelope.text or ""
        return "text", json.dumps({"text": text}, ensure_ascii=False)

    def _parse_feishu_response(
        self,
        resp: httpx.Response,
        *,
        fallback_message_id: str | None = None,
    ) -> DeliveryReceipt:
        if resp.status_code != 200:
            return classify_http_status(
                resp.status_code,
                headers=resp.headers,
                body=resp.text,
            )
        try:
            body = resp.json()
        except ValueError:
            return DeliveryReceipt(status="ok", message_id=fallback_message_id)
        code = body.get("code", 0)
        if code and code != 0:
            msg = str(body.get("msg", f"feishu error code {code}"))
            if code in _FEISHU_RATE_LIMIT_CODES:
                return DeliveryReceipt(status="rate_limited", retry_after_sec=1.0, error=msg)
            return DeliveryReceipt(status="permanent_error", error=f"code={code}: {msg}")
        data = body.get("data") if isinstance(body.get("data"), Mapping) else {}
        msg_id = data.get("message_id") or fallback_message_id
        return DeliveryReceipt(status="ok", message_id=str(msg_id) if msg_id else None)

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        """Send or patch a Feishu message/card and classify any error."""
        try:
            token = await self._get_tenant_access_token()
        except httpx.HTTPError as exc:
            return classify_httpx_error(exc)
        except (ValueError, KeyError, SecretResolutionError) as exc:
            return DeliveryReceipt(status="permanent_error", error=str(exc))

        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        try:
            if envelope.mode == "update":
                if not envelope.target_message_id:
                    return DeliveryReceipt(
                        status="permanent_error",
                        error="update mode requires target_message_id",
                    )
                _, content = self._build_message_payload(envelope)
                resp = await self._client().patch(
                    f"{self._api_base_url}/open-apis/im/v1/messages/{envelope.target_message_id}",
                    headers=headers,
                    json={"content": content},
                )
                return self._parse_feishu_response(
                    resp, fallback_message_id=envelope.target_message_id
                )

            if envelope.mode == "delete":
                if not envelope.target_message_id:
                    return DeliveryReceipt(
                        status="permanent_error",
                        error="delete mode requires target_message_id",
                    )
                resp = await self._client().delete(
                    f"{self._api_base_url}/open-apis/im/v1/messages/{envelope.target_message_id}",
                    headers=headers,
                )
                return self._parse_feishu_response(
                    resp, fallback_message_id=envelope.target_message_id
                )

            msg_type, content = self._build_message_payload(envelope)
            if envelope.target.reply_to_message_id:
                url = (
                    f"{self._api_base_url}/open-apis/im/v1/messages/"
                    f"{envelope.target.reply_to_message_id}/reply"
                )
                payload: dict[str, Any] = {"msg_type": msg_type, "content": content}
                if envelope.idempotency_key:
                    payload["uuid"] = envelope.idempotency_key[:50]
                resp = await self._client().post(url, headers=headers, json=payload)
            else:
                url = f"{self._api_base_url}/open-apis/im/v1/messages"
                payload = {
                    "receive_id": envelope.target.chat_id,
                    "msg_type": msg_type,
                    "content": content,
                }
                if envelope.idempotency_key:
                    payload["uuid"] = envelope.idempotency_key[:50]
                resp = await self._client().post(
                    url,
                    params={"receive_id_type": self._receive_id_type},
                    headers=headers,
                    json=payload,
                )
            return self._parse_feishu_response(resp)
        except httpx.HTTPError as exc:
            return classify_httpx_error(exc)


def _feishu_factory(
    channel_cfg: ChannelConfig,
    secret_resolver: SecretResolver,
    **kwargs: Any,
) -> FeishuChannelAdapter:
    return FeishuChannelAdapter(channel_cfg, secret_resolver, **kwargs)


register_channel_adapter("feishu", _feishu_factory)

__all__ = [
    "DEFAULT_FEISHU_API_BASE",
    "FEISHU_CAPABILITIES",
    "FeishuChannelAdapter",
    "normalize_feishu_card_action",
    "normalize_feishu_message_event",
    "render_feishu_card",
]
