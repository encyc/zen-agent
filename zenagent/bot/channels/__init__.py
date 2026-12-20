"""Channel adapters and factory for ``zenagent.bot``."""

from __future__ import annotations

from zenagent.bot.channels.base import (
    BaseChannelAdapter,
    ChannelAdapterError,
    ChannelAdapterFactory,
    ChannelConfig,
    InteractionHandler,
    MessageCallback,
    OptionalDependencyError,
    chunk_text,
    classify_http_status,
    classify_httpx_error,
    create_channel_adapter,
    parse_retry_after,
    register_channel_adapter,
    require_optional_dependency,
    resolve_channel_credentials,
)
from zenagent.bot.channels.desktop_room import (
    DESKTOP_ROOM_CAPABILITIES,
    DesktopRoomAdapter,
    room_message_to_dict,
)
from zenagent.bot.channels.dingtalk import (
    DEFAULT_DINGTALK_API_BASE,
    DINGTALK_CAPABILITIES,
    DingTalkChannelAdapter,
    normalize_dingtalk_card_callback,
    normalize_dingtalk_message_event,
    render_dingtalk_ai_card_data,
    render_dingtalk_card,
)
from zenagent.bot.channels.feishu import (
    DEFAULT_FEISHU_API_BASE,
    FEISHU_CAPABILITIES,
    FeishuChannelAdapter,
    normalize_feishu_card_action,
    normalize_feishu_message_event,
    render_feishu_card,
)
from zenagent.bot.channels.web import (
    MOCK_CAPABILITIES,
    WEB_CAPABILITIES,
    MockChannelAdapter,
    WebChannelAdapter,
)

__all__ = [
    "DEFAULT_DINGTALK_API_BASE",
    "DEFAULT_FEISHU_API_BASE",
    "DESKTOP_ROOM_CAPABILITIES",
    "DINGTALK_CAPABILITIES",
    "FEISHU_CAPABILITIES",
    "MOCK_CAPABILITIES",
    "WEB_CAPABILITIES",
    "BaseChannelAdapter",
    "ChannelAdapterError",
    "ChannelAdapterFactory",
    "ChannelConfig",
    "DesktopRoomAdapter",
    "DingTalkChannelAdapter",
    "FeishuChannelAdapter",
    "InteractionHandler",
    "MessageCallback",
    "MockChannelAdapter",
    "OptionalDependencyError",
    "WebChannelAdapter",
    "chunk_text",
    "classify_http_status",
    "classify_httpx_error",
    "create_channel_adapter",
    "normalize_dingtalk_card_callback",
    "normalize_dingtalk_message_event",
    "normalize_feishu_card_action",
    "normalize_feishu_message_event",
    "parse_retry_after",
    "register_channel_adapter",
    "render_dingtalk_ai_card_data",
    "render_dingtalk_card",
    "render_feishu_card",
    "require_optional_dependency",
    "resolve_channel_credentials",
    "room_message_to_dict",
]
