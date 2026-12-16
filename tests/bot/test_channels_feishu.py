"""Unit tests for ``zenagent.bot.channels.feishu``."""

from __future__ import annotations

import builtins
import json
from typing import Any

import httpx
import pytest

from zenagent.bot.channels.base import OptionalDependencyError
from zenagent.bot.channels.feishu import (
    FeishuChannelAdapter,
    normalize_feishu_card_action,
    normalize_feishu_message_event,
    render_feishu_card,
)
from zenagent.bot.protocol import (
    CardButton,
    CardSection,
    ChannelAdapter,
    DeliveryTarget,
    FileBlock,
    ImageBlock,
    InboundEnvelope,
    InteractionCallback,
    OutboundEnvelope,
    RichCardIR,
    TextBlock,
)
from zenagent.bot.secrets import SecretResolver
from zenagent.bot.spec import ChannelBindingSpec


def _make_cfg(channel_id: str = "feishu-ops") -> ChannelBindingSpec:
    return ChannelBindingSpec(
        id=channel_id,
        type="feishu",
        transport="websocket",
        credentials_ref="secret://feishu/ops-bot",
    )


def _make_resolver() -> SecretResolver:
    return SecretResolver(
        overrides={
            "secret://feishu/ops-bot": {
                "app_id": "cli_test_app",
                "app_secret": "sec_test_secret_value",
            }
        }
    )


def test_normalize_feishu_group_dm_thread_and_media() -> None:
    group_event = {
        "header": {"event_id": "evt_1", "tenant_key": "t_1"},
        "event": {
            "sender": {
                "sender_id": {"open_id": "ou_alice"},
                "sender_type": "user",
                "name": "Alice",
            },
            "message": {
                "message_id": "om_1",
                "chat_id": "oc_group_1",
                "chat_type": "group",
                "message_type": "text",
                "content": json.dumps({"text": "@_user_1 check logs"}),
                "mentions": [{"key": "@_user_1", "name": "ops-bot", "id": {"open_id": "ou_bot"}}],
                "create_time": "1734320000000",
            },
        },
    }
    env = normalize_feishu_message_event(group_event, account_id="feishu-ops")
    assert env.event_id == "evt_1"
    assert env.channel_type == "feishu"
    assert env.chat_type == "group"
    assert env.chat_id == "oc_group_1"
    assert env.sender.platform_uid == "ou_alice"
    assert env.sender.tenant_uid == "t_1"
    assert env.mentions == ["ops-bot"]
    assert env.plain_text() == "@_user_1 check logs"

    dm_event = {
        "header": {"event_id": "evt_2"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_bob"}, "sender_type": "user"},
            "message": {
                "message_id": "om_2",
                "chat_id": "oc_dm_bob",
                "chat_type": "p2p",
                "message_type": "image",
                "content": json.dumps({"image_key": "img_v2_abc"}),
            },
        },
    }
    dm_env = normalize_feishu_message_event(dm_event, account_id="feishu-ops")
    assert dm_env.chat_type == "dm"
    assert isinstance(dm_env.content_blocks[0], ImageBlock)
    assert dm_env.content_blocks[0].alt == "img_v2_abc"

    thread_event = {
        "header": {"event_id": "evt_3"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_carol"}, "sender_type": "user"},
            "message": {
                "message_id": "om_3",
                "root_id": "om_root",
                "parent_id": "om_2",
                "chat_id": "oc_group_1",
                "chat_type": "group",
                "message_type": "file",
                "content": json.dumps({"file_key": "file_xyz", "file_name": "trace.log"}),
            },
        },
    }
    th_env = normalize_feishu_message_event(thread_event, account_id="feishu-ops")
    assert th_env.chat_type == "thread"
    assert th_env.thread_id == "om_root"
    assert th_env.reply_to_id == "om_2"
    assert isinstance(th_env.content_blocks[0], FileBlock)
    assert th_env.content_blocks[0].name == "trace.log"


def test_render_feishu_card_with_approval_buttons() -> None:
    card = RichCardIR(
        title="Tool Approval Required",
        status_badge="pending approval",
        sections=[
            CardSection(kind="markdown", content="Run `deploy --env prod`?"),
            CardSection(kind="fields", fields=[("Tool", "bash"), ("Risk", "high")]),
            CardSection(
                kind="tool_progress_list",
                items=[{"name": "read_file", "status": "done"}],
            ),
        ],
        actions=[
            CardButton(
                action_id="approval.allow",
                label="Approve",
                style="primary",
                payload={"action_type": "approval.allow", "ticket_id": "tk_1", "nonce": "n_1"},
            ),
            CardButton(
                action_id="approval.deny",
                label="Deny",
                style="danger",
                payload={"action_type": "approval.deny", "ticket_id": "tk_1", "nonce": "n_1"},
            ),
        ],
        trace_id="tr_123",
        usage_hint="1200 tokens",
    )
    rendered = render_feishu_card(card)
    assert rendered["schema"] == "2.0"
    assert rendered["header"]["title"]["content"] == "Tool Approval Required"
    assert rendered["header"]["template"] == "orange"
    assert rendered["header"]["text_tag_list"][0]["text"]["content"] == "pending approval"
    elements = rendered["body"]["elements"]
    action_blocks = [e for e in elements if e["tag"] == "action"]
    assert len(action_blocks) == 1
    buttons = action_blocks[0]["actions"]
    assert len(buttons) == 2
    assert buttons[0]["type"] == "primary"
    assert buttons[0]["value"]["ticket_id"] == "tk_1"
    assert buttons[0]["value"]["nonce"] == "n_1"
    assert buttons[1]["type"] == "danger"


def test_normalize_feishu_card_action() -> None:
    raw = {
        "header": {"event_id": "cb_evt_1", "tenant_key": "t_1"},
        "event": {
            "operator": {"open_id": "ou_admin", "name": "Admin"},
            "context": {"open_chat_id": "oc_group_1", "open_message_id": "om_card_1"},
            "action": {
                "value": {
                    "action_type": "approval.allow",
                    "ticket_id": "tk_42",
                    "nonce": "nonce_xyz",
                }
            },
        },
    }
    cb = normalize_feishu_card_action(raw, account_id="feishu-ops")
    assert cb.callback_id == "cb_evt_1"
    assert cb.channel_type == "feishu"
    assert cb.chat_id == "oc_group_1"
    assert cb.message_id == "om_card_1"
    assert cb.actor.platform_uid == "ou_admin"
    assert cb.action_type == "approval.allow"
    assert cb.ticket_id == "tk_42"
    assert cb.nonce == "nonce_xyz"


async def test_feishu_send_update_and_error_classification() -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []
    mode_state = {"next_status": 200, "retry_after": "3", "timeout": False}

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t_tok", "expire": 7200})
        if mode_state["timeout"]:
            raise httpx.ReadTimeout("timed out", request=request)
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        calls.append((request.method, request.url.path, body))
        status = int(mode_state["next_status"])
        if status == 429:
            return httpx.Response(
                429,
                headers={"Retry-After": str(mode_state["retry_after"])},
                text="rate limited",
            )
        if status >= 400:
            return httpx.Response(status, text="error")
        return httpx.Response(200, json={"code": 0, "data": {"message_id": "om_sent_1"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    adapter = FeishuChannelAdapter(_make_cfg(), _make_resolver(), http_client=client)
    assert isinstance(adapter, ChannelAdapter)

    target = DeliveryTarget(channel_id="feishu-ops", chat_id="oc_group_1")
    card = RichCardIR(title="Status", status_badge="running", sections=[CardSection(content="Working...")])

    # Send card
    r_send = await adapter.send(OutboundEnvelope(target=target, mode="send", card=card))
    assert r_send.ok
    assert r_send.message_id == "om_sent_1"
    assert calls[-1][0] == "POST"
    assert calls[-1][1] == "/open-apis/im/v1/messages"
    assert calls[-1][2]["msg_type"] == "interactive"

    # Patch update
    r_upd = await adapter.send(
        OutboundEnvelope(target=target, mode="update", target_message_id="om_sent_1", card=card)
    )
    assert r_upd.ok
    assert r_upd.message_id == "om_sent_1"
    assert calls[-1][0] == "PATCH"
    assert calls[-1][1] == "/open-apis/im/v1/messages/om_sent_1"

    # 429 -> rate_limited
    mode_state["next_status"] = 429
    mode_state["retry_after"] = "4.5"
    r_429 = await adapter.send(OutboundEnvelope(target=target, mode="send", text="hi"))
    assert r_429.status == "rate_limited"
    assert r_429.retry_after_sec == pytest.approx(4.5)

    # 503 -> transient
    mode_state["next_status"] = 503
    r_503 = await adapter.send(OutboundEnvelope(target=target, mode="send", text="hi"))
    assert r_503.status == "transient"

    # 403 -> permanent_error
    mode_state["next_status"] = 403
    r_403 = await adapter.send(OutboundEnvelope(target=target, mode="send", text="hi"))
    assert r_403.status == "permanent_error"

    # Timeout -> uncertain
    mode_state["timeout"] = True
    r_to = await adapter.send(OutboundEnvelope(target=target, mode="send", text="hi"))
    assert r_to.status == "uncertain"

    await client.aclose()


async def test_feishu_custom_ws_driver_and_missing_optional_dep(monkeypatch: pytest.MonkeyPatch) -> None:
    received_msgs: list[InboundEnvelope] = []
    received_cbs: list[InteractionCallback] = []

    async def _on_msg(env: InboundEnvelope) -> None:
        received_msgs.append(env)

    async def _on_cb(cb: InteractionCallback) -> None:
        received_cbs.append(cb)

    class _FakeWS:
        def __init__(self) -> None:
            self.started = False
            self.stopped = False

        async def start(self, on_msg: Any, on_cb: Any) -> None:
            self.started = True
            await on_msg(
                {
                    "header": {"event_id": "evt_ws_1"},
                    "event": {
                        "sender": {"sender_id": {"open_id": "ou_1"}},
                        "message": {
                            "message_id": "om_ws_1",
                            "chat_id": "oc_1",
                            "chat_type": "group",
                            "message_type": "text",
                            "content": json.dumps({"text": "hello"}),
                        },
                    },
                }
            )
            await on_cb(
                {
                    "header": {"event_id": "cb_ws_1"},
                    "event": {
                        "operator": {"open_id": "ou_1"},
                        "context": {"open_chat_id": "oc_1", "open_message_id": "om_ws_1"},
                        "action": {"value": {"action_type": "run.cancel", "ticket_id": "tk_9", "nonce": "n9"}},
                    },
                }
            )

        async def stop(self) -> None:
            self.stopped = True

    ws = _FakeWS()
    adapter = FeishuChannelAdapter(_make_cfg(), _make_resolver(), ws_driver=ws)
    await adapter.start(_on_msg, _on_cb)
    assert ws.started
    assert len(received_msgs) == 1
    assert received_msgs[0].content_blocks == [TextBlock(text="hello")]
    assert len(received_cbs) == 1
    assert received_cbs[0].action_type == "run.cancel"
    health = await adapter.health()
    assert health.status == "healthy"
    assert health.last_event_at is not None
    await adapter.stop()
    assert ws.stopped
    assert (await adapter.health()).status == "disconnected"

    # Simulate missing lark_oapi
    real_import = builtins.__import__

    def _block_lark(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "lark_oapi":
            raise ImportError("No module named 'lark_oapi'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_lark)
    import importlib

    real_import_module = importlib.import_module

    def _block_import_module(name: str, package: str | None = None) -> Any:
        if name == "lark_oapi":
            raise ImportError("No module named 'lark_oapi'")
        return real_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", _block_import_module)
    adapter_no_ws = FeishuChannelAdapter(_make_cfg(), _make_resolver())
    with pytest.raises(OptionalDependencyError, match=r"pip install 'zenagent-py\[bot\]'"):
        await adapter_no_ws.start(_on_msg, _on_cb)
