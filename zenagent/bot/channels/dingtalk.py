"""DingTalk Channel Adapter: Stream inbound, AI Card/ActionCard outbound, group/DM fallback."""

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

DEFAULT_DINGTALK_API_BASE = "https://api.dingtalk.com"

DINGTALK_CAPABILITIES = ChannelCapabilities(
    supports_streaming_card=True,
    supports_edit_message=True,
    supports_threads=False,
    supports_interactive_cards=True,
    supports_attachments=True,
    supports_reactions=False,
    max_message_chars=4000,
    min_edit_interval_ms=500,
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


def render_dingtalk_card(card: RichCardIR) -> dict[str, Any]:
    """Render a :class:`RichCardIR` into a DingTalk ActionCard or Markdown payload."""
    markdown_body = card.to_markdown()
    if card.actions:
        btns: list[dict[str, Any]] = []
        for btn in card.actions:
            payload = dict(btn.payload)
            payload.setdefault("action_id", btn.action_id)
            btns.append(
                {
                    "title": btn.label,
                    "actionURL": f"dtmd://dingtalkclient/sendMessage?content={json.dumps(payload, ensure_ascii=False)}",
                    "style": btn.style,
                    "payload": payload,
                }
            )
        return {
            "msgtype": "actionCard",
            "actionCard": {
                "title": card.title,
                "text": markdown_body,
                "btnOrientation": "1",
                "btns": btns,
            },
        }
    return {
        "msgtype": "markdown",
        "markdown": {
            "title": card.title,
            "text": markdown_body,
        },
    }


def render_dingtalk_ai_card_data(card: RichCardIR) -> dict[str, Any]:
    """Render a :class:`RichCardIR` into a DingTalk AI Card ``cardData`` update dict."""
    actions_data = [
        {
            "action_id": btn.action_id,
            "label": btn.label,
            "style": btn.style,
            "payload": dict(btn.payload),
        }
        for btn in card.actions
    ]
    return {
        "cardParamMap": {
            "title": card.title,
            "status_badge": card.status_badge,
            "content": card.to_markdown(),
            "trace_id": card.trace_id,
            "usage_hint": card.usage_hint,
            "actions": json.dumps(actions_data, ensure_ascii=False),
        }
    }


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


def _extract_dingtalk_blocks(raw_event: Mapping[str, Any]) -> list[ContentBlock]:
    msgtype = str(raw_event.get("msgtype", "text")).lower()
    if msgtype == "text":
        text_obj = raw_event.get("text")
        if isinstance(text_obj, Mapping):
            text = str(text_obj.get("content", "")).strip()
        else:
            text = str(raw_event.get("content", "")).strip()
        return [TextBlock(text=text)] if text else []
    content = _as_map(raw_event.get("content"))
    if msgtype == "picture":
        code = str(content.get("downloadCode", ""))
        return [ImageBlock(url=f"dingtalk://media/{code}" if code else None, alt=code)]
    if msgtype == "file":
        code = str(content.get("downloadCode", ""))
        name = str(content.get("fileName", code or "attachment"))
        return [FileBlock(name=name, url=f"dingtalk://media/{code}" if code else None)]
    if msgtype == "richtext":
        blocks: list[ContentBlock] = []
        for elem in content.get("richText", []) or []:
            if not isinstance(elem, Mapping):
                continue
            if elem.get("text"):
                blocks.append(TextBlock(text=str(elem["text"]).strip()))
            elif elem.get("downloadCode"):
                code = str(elem["downloadCode"])
                blocks.append(ImageBlock(url=f"dingtalk://media/{code}", alt=code))
        return blocks
    fallback = str(content.get("text") or raw_event.get("text") or "").strip()
    return [TextBlock(text=fallback)] if fallback else []


def normalize_dingtalk_message_event(
    raw_event: Mapping[str, Any],
    *,
    account_id: str,
) -> InboundEnvelope:
    """Normalize a DingTalk Stream chatbot message event to :class:`InboundEnvelope`."""
    conv_type = str(raw_event.get("conversationType", "2"))
    chat_type: ChatType = "dm" if conv_type in {"1", "dm", "private"} else "group"
    chat_id = str(
        raw_event.get("conversationId")
        or raw_event.get("openConversationId")
        or raw_event.get("senderStaffId")
        or raw_event.get("senderId")
        or ""
    )
    msg_id = str(raw_event.get("msgId") or raw_event.get("messageId") or "")

    mentions: list[str] = []
    for at in raw_event.get("atUsers", []) or []:
        if not isinstance(at, Mapping):
            continue
        uid = at.get("staffId") or at.get("dingtalkId")
        if uid:
            mentions.append(str(uid))
    if raw_event.get("isInAtList") and raw_event.get("chatbotUserId"):
        bot_uid = str(raw_event["chatbotUserId"])
        if bot_uid not in mentions:
            mentions.append(bot_uid)

    platform_uid = str(raw_event.get("senderStaffId") or raw_event.get("senderId") or "")
    tenant_uid = raw_event.get("senderCorpId") or raw_event.get("chatbotCorpId")
    sender = ExternalSender(
        platform_uid=platform_uid,
        display_name=str(raw_event.get("senderNick", "")),
        is_bot=False,
        tenant_uid=str(tenant_uid) if tenant_uid else None,
    )

    raw_metadata: dict[str, Any] = {
        "conversationType": conv_type,
        "msgtype": raw_event.get("msgtype", "text"),
        "senderStaffId": raw_event.get("senderStaffId"),
        "robotCode": raw_event.get("robotCode"),
    }
    if "sessionWebhook" in raw_event:
        raw_metadata["sessionWebhook"] = raw_event.get("sessionWebhook")
    if "sessionWebhookExpiredTime" in raw_event:
        raw_metadata["sessionWebhookExpiredTime"] = raw_event.get("sessionWebhookExpiredTime")

    return InboundEnvelope(
        event_id=msg_id,
        channel_type="dingtalk",
        account_id=account_id,
        chat_type=chat_type,
        chat_id=chat_id,
        sender=sender,
        message_id=msg_id,
        mentions=mentions,
        content_blocks=_extract_dingtalk_blocks(raw_event),
        received_at=_parse_timestamp_ms(raw_event.get("createAt")),
        raw_metadata=raw_metadata,
    )


def normalize_dingtalk_card_callback(
    raw_event: Mapping[str, Any],
    *,
    account_id: str,
) -> InteractionCallback:
    """Normalize a DingTalk interactive card / ActionCard callback to :class:`InteractionCallback`."""
    content_raw = raw_event.get("content")
    if isinstance(content_raw, str) and content_raw.strip():
        try:
            content = json.loads(content_raw)
        except json.JSONDecodeError:
            content = {}
    elif isinstance(content_raw, Mapping):
        content = dict(content_raw)
    else:
        content = {}

    private_data = _as_map(content.get("cardPrivateData"))
    params = _as_map(private_data.get("params")) or _as_map(raw_event.get("params"))
    payload = dict(params)

    raw_action_type = str(
        payload.get("action_type") or payload.get("action_id") or "approval.deny"
    )
    if raw_action_type not in _VALID_INTERACTION_ACTIONS:
        raise ValueError(f"unsupported DingTalk card action_type: {raw_action_type!r}")
    action_type = cast(InteractionActionType, raw_action_type)

    actor_uid = str(raw_event.get("userId") or raw_event.get("senderStaffId") or "")
    tenant_uid = raw_event.get("corpId")
    actor = ExternalSender(
        platform_uid=actor_uid,
        display_name=str(raw_event.get("userName", "")),
        is_bot=False,
        tenant_uid=str(tenant_uid) if tenant_uid else None,
    )

    message_id = str(raw_event.get("outTrackId") or raw_event.get("messageId") or "")
    chat_id = str(
        raw_event.get("openConversationId")
        or raw_event.get("conversationId")
        or payload.get("chat_id")
        or ""
    )
    callback_id = str(
        raw_event.get("callbackId")
        or raw_event.get("eventId")
        or f"{message_id}:{payload.get('nonce', '')}"
    )

    return InteractionCallback(
        callback_id=callback_id,
        channel_type="dingtalk",
        account_id=account_id,
        chat_id=chat_id,
        message_id=message_id,
        actor=actor,
        action_type=action_type,
        ticket_id=str(payload.get("ticket_id", "")),
        nonce=str(payload.get("nonce", "")),
        payload=payload,
    )


class DingTalkChannelAdapter(BaseChannelAdapter):
    """DingTalk channel adapter using lazy ``dingtalk-stream`` inbound and REST/Webhook outbound."""

    def __init__(
        self,
        channel_cfg: ChannelConfig,
        secret_resolver: SecretResolver | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
        stream_driver: Any = None,
        api_base_url: str = DEFAULT_DINGTALK_API_BASE,
        access_token: str | None = None,
        robot_code: str | None = None,
    ) -> None:
        super().__init__(
            channel_type="dingtalk",
            account_id=channel_cfg.id,
            capabilities=DINGTALK_CAPABILITIES,
            secret_resolver=secret_resolver,
            credentials_ref=channel_cfg.credentials_ref,
        )
        self._channel_cfg = channel_cfg
        self._http_client = http_client
        self._owns_http_client = http_client is None
        self._stream_driver = stream_driver
        self._stream_task: asyncio.Task[Any] | None = None
        self._api_base_url = api_base_url.rstrip("/")
        self._cached_token: str | None = access_token
        self._token_expires_at: float = float("inf") if access_token else 0.0
        self._robot_code = robot_code
        self._chat_types: dict[str, ChatType] = {}
        self._dm_user_ids: dict[str, str] = {}

    def _client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=15.0)
            self._owns_http_client = True
        return self._http_client

    def remember_chat(
        self,
        chat_id: str,
        chat_type: ChatType,
        *,
        dm_user_id: str | None = None,
    ) -> None:
        """Record chat routing metadata so expired-webhook fallback picks the right API."""
        self._chat_types[chat_id] = chat_type
        if chat_type == "dm" and dm_user_id:
            self._dm_user_ids[chat_id] = dm_user_id

    def _resolve_chat_type(self, chat_id: str) -> ChatType:
        known = self._chat_types.get(chat_id)
        if known is not None:
            return known
        if chat_id.startswith("cid"):
            return "group"
        return "dm"

    async def handle_message_event(self, raw_event: Mapping[str, Any]) -> InboundEnvelope:
        """Normalize, remember chat routing metadata, and dispatch a DingTalk message event."""
        envelope = normalize_dingtalk_message_event(raw_event, account_id=self.account_id)
        self.remember_chat(
            envelope.chat_id,
            envelope.chat_type,
            dm_user_id=envelope.sender.platform_uid if envelope.chat_type == "dm" else None,
        )
        await self.emit_message(envelope)
        return envelope

    async def handle_card_callback(self, raw_event: Mapping[str, Any]) -> InteractionCallback:
        """Normalize and dispatch a DingTalk card interaction callback."""
        callback = normalize_dingtalk_card_callback(raw_event, account_id=self.account_id)
        await self.emit_interaction(callback)
        return callback

    async def _start_transport(self) -> None:
        if self._stream_driver is not None:
            start_fn = getattr(self._stream_driver, "start", None)
            if callable(start_fn):
                res = start_fn(self.handle_message_event, self.handle_card_callback)
                if asyncio.iscoroutine(res):
                    await res
            self.set_health("healthy", "custom stream driver connected")
            return

        if self._channel_cfg.transport not in {"websocket", "stream"}:
            self.set_health("healthy", f"transport={self._channel_cfg.transport}")
            return

        dt_stream = require_optional_dependency("dingtalk_stream", "DingTalk Stream transport")
        creds = self.resolve_credentials()
        client_id = creds.get("client_id") or creds.get("app_key") or ""
        client_secret = creds.get("client_secret") or creds.get("app_secret") or ""
        if not client_id or not client_secret:
            raise ValueError(
                "DingTalk credentials require 'client_id'/'client_secret' (or 'app_key'/'app_secret')"
            )

        adapter = self

        async def _process_chatbot(_self: Any, callback: Any) -> tuple[str, str]:
            await adapter.handle_message_event(callback.data)
            return dt_stream.AckMessage.STATUS_OK, "OK"

        async def _process_card(_self: Any, callback: Any) -> tuple[str, str]:
            await adapter.handle_card_callback(callback.data)
            return dt_stream.AckMessage.STATUS_OK, "OK"

        chatbot_handler_cls = type(
            "_ChatbotHandler", (dt_stream.ChatbotHandler,), {"process": _process_chatbot}
        )
        card_handler_cls = type(
            "_CardHandler", (dt_stream.CallbackHandler,), {"process": _process_card}
        )

        credential = dt_stream.Credential(client_id, client_secret)
        client = dt_stream.DingTalkStreamClient(credential)
        client.register_callback_handler(
            dt_stream.ChatbotMessage.TOPIC, chatbot_handler_cls()
        )
        client.register_callback_handler(
            dt_stream.CardCallbackMessage.TOPIC, card_handler_cls()
        )
        self._stream_driver = client
        self._stream_task = asyncio.create_task(client.start())
        self.set_health("healthy", "dingtalk stream started")

    async def _stop_transport(self) -> None:
        if self._stream_driver is not None:
            stop_fn = getattr(self._stream_driver, "stop", None)
            if callable(stop_fn):
                res = stop_fn()
                if asyncio.iscoroutine(res):
                    await res
        if self._stream_task is not None and not self._stream_task.done():
            self._stream_task.cancel()
            try:
                await self._stream_task
            except asyncio.CancelledError:
                pass
        self._stream_task = None
        if self._owns_http_client and self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None

    async def _get_access_token(self) -> str:
        now = time.monotonic()
        if self._cached_token and now < self._token_expires_at - 60:
            return self._cached_token
        creds = self.resolve_credentials()
        if creds.get("access_token"):
            self._cached_token = creds["access_token"]
            self._token_expires_at = now + 3600
            return self._cached_token
        app_key = creds.get("app_key") or creds.get("client_id") or ""
        app_secret = creds.get("app_secret") or creds.get("client_secret") or ""
        if not app_key or not app_secret:
            raise ValueError(
                "DingTalk credentials require 'app_key'/'app_secret' (or 'client_id'/'client_secret')"
            )
        resp = await self._client().post(
            f"{self._api_base_url}/v1.0/oauth2/accessToken",
            json={"appKey": app_key, "appSecret": app_secret},
        )
        resp.raise_for_status()
        data = resp.json()
        token = str(data.get("accessToken", ""))
        if not token:
            raise ValueError(f"DingTalk token response missing accessToken: {data}")
        expire = float(data.get("expireIn", 7200))
        self._cached_token = token
        self._token_expires_at = now + expire
        return token

    def _get_robot_code(self) -> str:
        if self._robot_code:
            return self._robot_code
        creds = self.resolve_credentials()
        return creds.get("robot_code") or creds.get("client_id") or creds.get("app_key") or ""

    def _is_webhook_valid(self, envelope: OutboundEnvelope) -> bool:
        webhook = envelope.target.ephemeral_webhook
        if not webhook:
            return False
        exp = envelope.target.ephemeral_webhook_expires_at
        if exp is None:
            return True
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        return exp > datetime.now(UTC)

    def _build_webhook_payload(self, envelope: OutboundEnvelope) -> dict[str, Any]:
        if envelope.card is not None:
            return render_dingtalk_card(envelope.card)
        return {"msgtype": "text", "text": {"content": envelope.text or ""}}

    def _build_openapi_msg(self, envelope: OutboundEnvelope) -> tuple[str, dict[str, Any]]:
        if envelope.card is not None:
            rendered = render_dingtalk_card(envelope.card)
            if rendered["msgtype"] == "actionCard":
                ac = rendered["actionCard"]
                return "sampleActionCard6", {
                    "title": ac["title"],
                    "text": ac["text"],
                    "btns": ac["btns"],
                }
            md = rendered["markdown"]
            return "sampleMarkdown", {"title": md["title"], "text": md["text"]}
        return "sampleText", {"content": envelope.text or ""}

    def _parse_response(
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
        errcode = body.get("errcode")
        if errcode and errcode != 0:
            errmsg = str(body.get("errmsg", f"dingtalk errcode {errcode}"))
            if errcode in {88, 130101}:
                return DeliveryReceipt(status="rate_limited", retry_after_sec=1.0, error=errmsg)
            return DeliveryReceipt(status="permanent_error", error=f"errcode={errcode}: {errmsg}")
        msg_id = (
            body.get("processQueryKey")
            or body.get("outTrackId")
            or body.get("messageId")
            or fallback_message_id
        )
        return DeliveryReceipt(status="ok", message_id=str(msg_id) if msg_id else None)

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        """Send via valid ``sessionWebhook`` or fall back to group/DM OpenAPI, or update AI Card."""
        try:
            if envelope.mode == "update":
                if not envelope.target_message_id:
                    return DeliveryReceipt(
                        status="permanent_error",
                        error="update mode requires target_message_id",
                    )
                token = await self._get_access_token()
                card_data = (
                    render_dingtalk_ai_card_data(envelope.card)
                    if envelope.card is not None
                    else {"cardParamMap": {"content": envelope.text or ""}}
                )
                resp = await self._client().put(
                    f"{self._api_base_url}/v1.0/card/instances",
                    headers={
                        "x-acs-dingtalk-access-token": token,
                        "Content-Type": "application/json",
                    },
                    json={
                        "outTrackId": envelope.target_message_id,
                        "cardData": card_data,
                    },
                )
                return self._parse_response(
                    resp, fallback_message_id=envelope.target_message_id
                )

            if self._is_webhook_valid(envelope):
                webhook_url = cast(str, envelope.target.ephemeral_webhook)
                payload = self._build_webhook_payload(envelope)
                resp = await self._client().post(webhook_url, json=payload)
                return self._parse_response(resp)

            # Fallback when sessionWebhook is missing or expired (spec §1.3 & §4.2):
            # Group -> orgGroupMessages/send; DM -> oToMessages/batchSend.
            token = await self._get_access_token()
            robot_code = self._get_robot_code()
            msg_key, msg_param = self._build_openapi_msg(envelope)
            headers = {
                "x-acs-dingtalk-access-token": token,
                "Content-Type": "application/json",
            }
            chat_id = envelope.target.chat_id
            chat_type = self._resolve_chat_type(chat_id)
            if chat_type in {"group", "thread"}:
                resp = await self._client().post(
                    f"{self._api_base_url}/v1.0/robot/orgGroupMessages/send",
                    headers=headers,
                    json={
                        "robotCode": robot_code,
                        "openConversationId": chat_id,
                        "msgKey": msg_key,
                        "msgParam": json.dumps(msg_param, ensure_ascii=False),
                    },
                )
            else:
                user_id = self._dm_user_ids.get(chat_id, chat_id)
                resp = await self._client().post(
                    f"{self._api_base_url}/v1.0/robot/oToMessages/batchSend",
                    headers=headers,
                    json={
                        "robotCode": robot_code,
                        "userIds": [user_id],
                        "msgKey": msg_key,
                        "msgParam": json.dumps(msg_param, ensure_ascii=False),
                    },
                )
            return self._parse_response(resp)
        except httpx.HTTPError as exc:
            return classify_httpx_error(exc)
        except (ValueError, KeyError, SecretResolutionError) as exc:
            return DeliveryReceipt(status="permanent_error", error=str(exc))


def _dingtalk_factory(
    channel_cfg: ChannelConfig,
    secret_resolver: SecretResolver,
    **kwargs: Any,
) -> DingTalkChannelAdapter:
    return DingTalkChannelAdapter(channel_cfg, secret_resolver, **kwargs)


register_channel_adapter("dingtalk", _dingtalk_factory)

__all__ = [
    "DEFAULT_DINGTALK_API_BASE",
    "DINGTALK_CAPABILITIES",
    "DingTalkChannelAdapter",
    "normalize_dingtalk_card_callback",
    "normalize_dingtalk_message_event",
    "render_dingtalk_ai_card_data",
    "render_dingtalk_card",
]
