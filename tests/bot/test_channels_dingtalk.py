"""Unit tests for ``zenagent.bot.channels.dingtalk``."""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from zenagent.bot.channels.base import OptionalDependencyError
from zenagent.bot.channels.dingtalk import (
    DingTalkChannelAdapter,
    normalize_dingtalk_card_callback,
    normalize_dingtalk_message_event,
    render_dingtalk_ai_card_data,
    render_dingtalk_card,
)
from zenagent.bot.protocol import (
    CardButton,
    CardSection,
    ChannelAdapter,
    DeliveryTarget,
    InboundEnvelope,
    InteractionCallback,
    OutboundEnvelope,
    RichCardIR,
)
from zenagent.bot.secrets import SecretResolver
from zenagent.bot.spec import ChannelBindingSpec


def _make_cfg(channel_id: str = "dingtalk-ops") -> ChannelBindingSpec:
    return ChannelBindingSpec(
        id=channel_id,
        type="dingtalk",
        transport="websocket",
        credentials_ref="secret://dingtalk/ops-bot",
    )


def _make_resolver() -> SecretResolver:
    return SecretResolver(
        overrides={
            "secret://dingtalk/ops-bot": {
                "client_id": "ding_app_key",
                "client_secret": "ding_app_secret",
                "robot_code": "ding_robot_01",
            }
        }
    )


def test_normalize_dingtalk_group_and_dm_preserves_session_webhook() -> None:
    group_raw = {
        "conversationType": "2",
        "conversationId": "cidGroup12345",
        "msgId": "dt_msg_1",
        "msgtype": "text",
        "text": {"content": " check deploy status "},
        "senderStaffId": "staff_alice",
        "senderNick": "Alice",
        "senderCorpId": "corp_1",
        "atUsers": [{"staffId": "bot_staff_1"}],
        "sessionWebhook": "https://oapi.dingtalk.com/robot/sendBySession?session=abc",
        "sessionWebhookExpiredTime": 1734329999000,
        "createAt": 1734320000000,
    }
    env = normalize_dingtalk_message_event(group_raw, account_id="dingtalk-ops")
    assert env.channel_type == "dingtalk"
    assert env.chat_type == "group"
    assert env.chat_id == "cidGroup12345"
    assert env.sender.platform_uid == "staff_alice"
    assert env.mentions == ["bot_staff_1"]
    assert env.plain_text() == "check deploy status"
    assert env.raw_metadata["sessionWebhook"] == group_raw["sessionWebhook"]
    assert env.raw_metadata["sessionWebhookExpiredTime"] == 1734329999000

    dm_raw = {
        "conversationType": "1",
        "conversationId": "cidDmConv1",
        "msgId": "dt_msg_2",
        "msgtype": "text",
        "text": {"content": "hello privately"},
        "senderStaffId": "staff_bob",
        "senderNick": "Bob",
    }
    dm_env = normalize_dingtalk_message_event(dm_raw, account_id="dingtalk-ops")
    assert dm_env.chat_type == "dm"
    assert dm_env.sender.platform_uid == "staff_bob"


def test_render_dingtalk_cards_and_callback_normalization() -> None:
    card = RichCardIR(
        title="Approval Needed",
        status_badge="pending",
        sections=[CardSection(kind="markdown", content="Delete temp directory?")],
        actions=[
            CardButton(
                action_id="approval.allow",
                label="Allow",
                style="primary",
                payload={"action_type": "approval.allow", "ticket_id": "tk_7", "nonce": "n_7"},
            )
        ],
        trace_id="tr_dt_1",
    )
    rendered = render_dingtalk_card(card)
    assert rendered["msgtype"] == "actionCard"
    assert rendered["actionCard"]["title"] == "Approval Needed"
    assert rendered["actionCard"]["btns"][0]["payload"]["ticket_id"] == "tk_7"

    ai_data = render_dingtalk_ai_card_data(card)
    assert ai_data["cardParamMap"]["title"] == "Approval Needed"
    assert ai_data["cardParamMap"]["status_badge"] == "pending"

    plain_card = RichCardIR(title="Done", sections=[CardSection(content="All green.")])
    assert render_dingtalk_card(plain_card)["msgtype"] == "markdown"

    cb_raw = {
        "outTrackId": "card_track_1",
        "userId": "staff_admin",
        "userName": "Admin",
        "corpId": "corp_1",
        "openConversationId": "cidGroup12345",
        "content": json.dumps(
            {
                "cardPrivateData": {
                    "params": {
                        "action_type": "approval.always",
                        "ticket_id": "tk_7",
                        "nonce": "n_7",
                    }
                }
            }
        ),
    }
    cb = normalize_dingtalk_card_callback(cb_raw, account_id="dingtalk-ops")
    assert cb.channel_type == "dingtalk"
    assert cb.message_id == "card_track_1"
    assert cb.chat_id == "cidGroup12345"
    assert cb.actor.platform_uid == "staff_admin"
    assert cb.action_type == "approval.always"
    assert cb.ticket_id == "tk_7"
    assert cb.nonce == "n_7"


async def test_dingtalk_webhook_and_group_vs_dm_fallback_and_429() -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []
    state = {"status": 200, "retry_after": "2"}

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1.0/oauth2/accessToken":
            return httpx.Response(200, json={"accessToken": "dt_tok", "expireIn": 7200})
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((request.method, str(request.url), body))
        if state["status"] == 429:
            return httpx.Response(
                429,
                headers={"Retry-After": str(state["retry_after"])},
                text="too many requests",
            )
        if state["status"] >= 400:
            return httpx.Response(int(state["status"]), text="err")
        return httpx.Response(200, json={"processQueryKey": "pqk_1"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    adapter = DingTalkChannelAdapter(_make_cfg(), _make_resolver(), http_client=client)
    assert isinstance(adapter, ChannelAdapter)

    # Register one group chat and one DM chat via inbound events
    await adapter.handle_message_event(
        {
            "conversationType": "2",
            "conversationId": "cidGroupABC",
            "msgId": "m_g",
            "text": {"content": "hi group"},
            "senderStaffId": "u_alice",
        }
    )
    await adapter.handle_message_event(
        {
            "conversationType": "1",
            "conversationId": "cidDmXYZ",
            "msgId": "m_d",
            "text": {"content": "hi dm"},
            "senderStaffId": "u_bob",
        }
    )

    # 1. Valid sessionWebhook -> sends directly to sessionWebhook
    valid_target = DeliveryTarget(
        channel_id="dingtalk-ops",
        chat_id="cidGroupABC",
        ephemeral_webhook="https://oapi.dingtalk.com/robot/sendBySession?session=live",
        ephemeral_webhook_expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    r_wh = await adapter.send(OutboundEnvelope(target=valid_target, mode="send", text="fast reply"))
    assert r_wh.ok
    assert "sendBySession?session=live" in calls[-1][1]

    # 2. Expired sessionWebhook on GROUP -> MUST call orgGroupMessages/send (NOT oToMessages/batchSend)
    expired_group = DeliveryTarget(
        channel_id="dingtalk-ops",
        chat_id="cidGroupABC",
        ephemeral_webhook="https://oapi.dingtalk.com/robot/sendBySession?session=old",
        ephemeral_webhook_expires_at=datetime.now(UTC) - timedelta(seconds=5),
    )
    r_grp = await adapter.send(OutboundEnvelope(target=expired_group, mode="send", text="group fallback"))
    assert r_grp.ok
    assert calls[-1][1].endswith("/v1.0/robot/orgGroupMessages/send")
    assert calls[-1][2]["openConversationId"] == "cidGroupABC"
    assert calls[-1][2]["robotCode"] == "ding_robot_01"

    # 3. Expired sessionWebhook on DM -> MUST call oToMessages/batchSend (NOT orgGroupMessages/send)
    expired_dm = DeliveryTarget(
        channel_id="dingtalk-ops",
        chat_id="cidDmXYZ",
        ephemeral_webhook="https://oapi.dingtalk.com/robot/sendBySession?session=old_dm",
        ephemeral_webhook_expires_at=datetime.now(UTC) - timedelta(seconds=5),
    )
    r_dm = await adapter.send(OutboundEnvelope(target=expired_dm, mode="send", text="dm fallback"))
    assert r_dm.ok
    assert calls[-1][1].endswith("/v1.0/robot/oToMessages/batchSend")
    assert calls[-1][2]["userIds"] == ["u_bob"]

    # 4. Update mode -> PUT /v1.0/card/instances
    r_upd = await adapter.send(
        OutboundEnvelope(
            target=expired_group,
            mode="update",
            target_message_id="out_track_99",
            card=RichCardIR(title="Streaming", status_badge="running", sections=[CardSection(content="...")]),
        )
    )
    assert r_upd.ok
    assert calls[-1][0] == "PUT"
    assert calls[-1][1].endswith("/v1.0/card/instances")
    assert calls[-1][2]["outTrackId"] == "out_track_99"

    # 5. 429 rate_limited
    state["status"] = 429
    state["retry_after"] = "6"
    r_429 = await adapter.send(OutboundEnvelope(target=expired_group, mode="send", text="throttled"))
    assert r_429.status == "rate_limited"
    assert r_429.retry_after_sec == pytest.approx(6.0)

    await client.aclose()


async def test_dingtalk_missing_optional_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import_module = importlib.import_module

    def _block_stream(name: str, package: str | None = None) -> Any:
        if name == "dingtalk_stream":
            raise ImportError("No module named 'dingtalk_stream'")
        return real_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", _block_stream)

    async def _noop_msg(_env: InboundEnvelope) -> None:
        return None

    async def _noop_cb(_cb: InteractionCallback) -> None:
        return None

    adapter = DingTalkChannelAdapter(_make_cfg(), _make_resolver())
    with pytest.raises(OptionalDependencyError, match=r"pip install 'zenagent-py\[bot\]'"):
        await adapter.start(_noop_msg, _noop_cb)
