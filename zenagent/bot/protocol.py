"""Core channel protocol models and adapter contract for ``zenagent.bot``.

Pure stdlib dataclasses and structural Protocols so ``zenagent.bot.protocol``
imports cleanly in the minimal core environment (zero optional dependencies).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, runtime_checkable

ChannelType = Literal[
    "feishu",
    "dingtalk",
    "telegram",
    "slack",
    "discord",
    "web",
    "webhook",
    "mock",
]
ChatType = Literal["dm", "group", "thread"]
OutboundMode = Literal["send", "update", "delete", "typing", "reaction"]
DeliveryStatus = Literal[
    "ok",
    "rate_limited",
    "transient",
    "uncertain",
    "permanent_error",
]
CardButtonStyle = Literal["primary", "danger", "default"]
CardSectionKind = Literal["markdown", "fields", "tool_progress_list"]
ChannelHealthStatus = Literal["healthy", "degraded", "disconnected"]
InteractionActionType = Literal[
    "approval.allow",
    "approval.always",
    "approval.deny",
    "ask.answer",
    "run.cancel",
]


def _utc_now() -> datetime:
    return datetime.now(UTC)


# ------------------------------------------------------------ content blocks


@dataclass(frozen=True)
class TextBlock:
    """Plain or markdown text segment."""

    text: str
    kind: Literal["text"] = "text"


@dataclass(frozen=True)
class ImageBlock:
    """Inbound image reference."""

    url: str | None = None
    file_path: str | None = None
    mime_type: str | None = None
    alt: str = ""
    kind: Literal["image"] = "image"


@dataclass(frozen=True)
class FileBlock:
    """Inbound file attachment reference."""

    name: str
    url: str | None = None
    file_path: str | None = None
    mime_type: str | None = None
    size_bytes: int | None = None
    kind: Literal["file"] = "file"


@dataclass(frozen=True)
class QuoteBlock:
    """Quoted/replied message excerpt."""

    text: str
    message_id: str | None = None
    sender_name: str | None = None
    kind: Literal["quote"] = "quote"


ContentBlock = TextBlock | ImageBlock | FileBlock | QuoteBlock


# ------------------------------------------------------------------ inbound


@dataclass(frozen=True)
class ExternalSender:
    """Normalized platform user identity."""

    platform_uid: str
    display_name: str = ""
    is_bot: bool = False
    tenant_uid: str | None = None


@dataclass
class InboundEnvelope:
    """Platform-normalized inbound message event."""

    event_id: str
    channel_type: ChannelType
    account_id: str
    chat_type: ChatType
    chat_id: str
    sender: ExternalSender
    thread_id: str | None = None
    message_id: str = ""
    reply_to_id: str | None = None
    mentions: list[str] = field(default_factory=list)
    content_blocks: list[ContentBlock] = field(default_factory=list)
    received_at: datetime = field(default_factory=_utc_now)
    raw_metadata: dict[str, Any] = field(default_factory=dict)
    trace_id: str = ""

    def plain_text(self) -> str:
        """Concatenate text and quote blocks into a single prompt string."""
        parts: list[str] = []
        for block in self.content_blocks:
            if isinstance(block, TextBlock):
                parts.append(block.text)
            elif isinstance(block, QuoteBlock):
                prefix = f"[quote {block.sender_name}] " if block.sender_name else "[quote] "
                parts.append(f"{prefix}{block.text}")
        return "\n".join(p for p in parts if p).strip()


# ----------------------------------------------------------------- outbound


@dataclass(frozen=True)
class DeliveryTarget:
    """Normalized destination for an outbound message or card update."""

    channel_id: str
    chat_id: str
    thread_id: str | None = None
    reply_to_message_id: str | None = None
    ephemeral_webhook: str | None = None
    ephemeral_webhook_expires_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-compatible dictionary."""
        return {
            "channel_id": self.channel_id,
            "chat_id": self.chat_id,
            "thread_id": self.thread_id,
            "reply_to_message_id": self.reply_to_message_id,
            "ephemeral_webhook": self.ephemeral_webhook,
            "ephemeral_webhook_expires_at": (
                self.ephemeral_webhook_expires_at.isoformat()
                if self.ephemeral_webhook_expires_at is not None
                else None
            ),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DeliveryTarget:
        """Deserialize from a dictionary produced by :meth:`to_dict`."""
        raw_exp = data.get("ephemeral_webhook_expires_at")
        exp = datetime.fromisoformat(raw_exp) if isinstance(raw_exp, str) and raw_exp else None
        return cls(
            channel_id=str(data["channel_id"]),
            chat_id=str(data["chat_id"]),
            thread_id=data.get("thread_id"),
            reply_to_message_id=data.get("reply_to_message_id"),
            ephemeral_webhook=data.get("ephemeral_webhook"),
            ephemeral_webhook_expires_at=exp,
        )


@dataclass(frozen=True)
class AttachmentRef:
    """Outbound file or media attachment reference."""

    name: str
    file_path: str | None = None
    url: str | None = None
    mime_type: str | None = None


@dataclass(frozen=True)
class CardButton:
    """Interactive action button inside a :class:`RichCardIR`."""

    action_id: str
    label: str
    style: CardButtonStyle = "default"
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CardSection:
    """A semantic section within a :class:`RichCardIR`."""

    kind: CardSectionKind = "markdown"
    content: str = ""
    fields: list[tuple[str, str]] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class RichCardIR:
    """Cross-platform intermediate representation for structured IM cards."""

    title: str
    status_badge: str = ""
    sections: list[CardSection] = field(default_factory=list)
    actions: list[CardButton] = field(default_factory=list)
    trace_id: str = ""
    usage_hint: str = ""

    def to_markdown(self) -> str:
        """Render a plain Markdown fallback for channels without native cards."""
        lines: list[str] = []
        header = f"**{self.title}**"
        if self.status_badge:
            header = f"{header} [{self.status_badge}]"
        lines.append(header)
        for sec in self.sections:
            if sec.kind == "markdown" and sec.content:
                lines.append(sec.content)
            elif sec.kind == "fields" and sec.fields:
                lines.extend(f"- **{k}**: {v}" for k, v in sec.fields)
            elif sec.kind == "tool_progress_list" and sec.items:
                for item in sec.items:
                    name = item.get("name", "tool")
                    status = item.get("status", "")
                    lines.append(f"- `{name}`: {status}".rstrip(": "))
        footer_parts = [p for p in (self.trace_id and f"trace:{self.trace_id}", self.usage_hint) if p]
        if footer_parts:
            lines.append(f"_{' | '.join(footer_parts)}_")
        return "\n\n".join(lines)


@dataclass
class OutboundEnvelope:
    """Unified outbound message or card mutation sent through a ChannelAdapter."""

    target: DeliveryTarget
    mode: OutboundMode = "send"
    target_message_id: str | None = None
    text: str | None = None
    card: RichCardIR | None = None
    attachments: list[AttachmentRef] = field(default_factory=list)
    idempotency_key: str = ""


@dataclass(frozen=True)
class DeliveryReceipt:
    """Outcome of a single :meth:`ChannelAdapter.send` call."""

    status: DeliveryStatus
    message_id: str | None = None
    retry_after_sec: float | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


# --------------------------------------------------- capabilities & callback


@dataclass(frozen=True)
class ChannelCapabilities:
    """Feature matrix advertised by a ChannelAdapter."""

    supports_streaming_card: bool = False
    supports_edit_message: bool = False
    supports_threads: bool = False
    supports_interactive_cards: bool = False
    supports_attachments: bool = False
    supports_reactions: bool = False
    max_message_chars: int = 4000
    min_edit_interval_ms: int = 500


@dataclass(frozen=True)
class ChannelHealth:
    """Point-in-time health snapshot for a ChannelAdapter."""

    status: ChannelHealthStatus
    detail: str = ""
    connected_since: datetime | None = None
    last_event_at: datetime | None = None


@dataclass
class InteractionCallback:
    """Interactive button / card callback emitted by a ChannelAdapter."""

    callback_id: str
    channel_type: ChannelType
    account_id: str
    chat_id: str
    message_id: str
    actor: ExternalSender
    action_type: InteractionActionType
    ticket_id: str = ""
    nonce: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    received_at: datetime = field(default_factory=_utc_now)


@runtime_checkable
class ChannelAdapter(Protocol):
    """Unified channel transport contract (design spec §12.1)."""

    channel_type: str
    account_id: str
    capabilities: ChannelCapabilities

    async def start(
        self,
        on_message: Callable[[InboundEnvelope], Awaitable[None]],
        on_interaction: Callable[[InteractionCallback], Awaitable[None]],
    ) -> None: ...

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt: ...

    async def health(self) -> ChannelHealth: ...

    async def stop(self) -> None: ...


__all__ = [
    "AttachmentRef",
    "CardButton",
    "CardButtonStyle",
    "CardSection",
    "CardSectionKind",
    "ChannelAdapter",
    "ChannelCapabilities",
    "ChannelHealth",
    "ChannelHealthStatus",
    "ChannelType",
    "ChatType",
    "ContentBlock",
    "DeliveryReceipt",
    "DeliveryStatus",
    "DeliveryTarget",
    "ExternalSender",
    "FileBlock",
    "ImageBlock",
    "InboundEnvelope",
    "InteractionActionType",
    "InteractionCallback",
    "OutboundEnvelope",
    "OutboundMode",
    "QuoteBlock",
    "RichCardIR",
    "TextBlock",
]
