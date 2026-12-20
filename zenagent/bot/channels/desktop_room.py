"""In-process Desktop Collaboration Room adapter (pure stdlib + ``zenagent.bot``).

Routes Desktop Room messages (``@bot-id`` mentions or ``default_bot_id``) through
the standard ``BotGateway`` pipeline, persists timeline rows in ``room_messages``,
builds bounded shared room context prefixes for room turns, and pushes structured
``room_delta`` / ``room_message`` events to ``event_sink``.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from zenagent.bot.protocol import (
    ChannelCapabilities,
    ChannelHealth,
    DeliveryReceipt,
    ExternalSender,
    ImageBlock,
    InboundEnvelope,
    InteractionCallback,
    OutboundEnvelope,
    RichCardIR,
    TextBlock,
)
from zenagent.bot.store import BotStore, RoomMessageRecord

logger = logging.getLogger(__name__)

_MENTION_RE = re.compile(r"@([A-Za-z0-9._-]+)")
_FINAL_BADGES = frozenset({"done", "aborted", "error", "trigger"})
_CONTEXT_HEADER = "[Shared Collaboration Room Context — recent messages]"

DESKTOP_ROOM_CAPABILITIES = ChannelCapabilities(
    supports_streaming_card=True,
    supports_edit_message=True,
    supports_threads=True,
    supports_interactive_cards=True,
    supports_attachments=True,
    supports_reactions=False,
    max_message_chars=65536,
    min_edit_interval_ms=0,
)


def _serialize_card(card: RichCardIR, *, session_key: str = "") -> dict[str, Any]:
    data: dict[str, Any] = {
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
    if session_key:
        data["session_key"] = session_key
    return data


def _extract_card_body(card: RichCardIR) -> str:
    parts: list[str] = []
    for sec in card.sections:
        if sec.kind == "markdown" and sec.content:
            parts.append(sec.content)
        elif sec.kind == "fields" and sec.fields:
            parts.extend(f"- **{k}**: {v}" for k, v in sec.fields)
    return "\n\n".join(parts).strip() or card.to_markdown()


def room_message_to_dict(record: RoomMessageRecord) -> dict[str, Any]:
    """Serialize a :class:`RoomMessageRecord` into a JSON-compatible dictionary."""
    return {
        "id": record.id,
        "trace_id": record.trace_id,
        "source": record.source,
        "sender_id": record.sender_id,
        "sender_name": record.sender_name,
        "bot_id": record.bot_id,
        "text": record.text,
        "card": record.card,
        "card_json": record.card_json,
        "parent_message_id": record.parent_message_id,
        "created_at": record.created_at.isoformat(),
    }


def _normalize_mentions(text: str, explicit: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    candidates = [*(m.strip().lstrip("@") for m in explicit), *_MENTION_RE.findall(text)]
    for item in candidates:
        clean = item.strip()
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(clean)
    return ordered


@dataclass
class _PendingOutbound:
    message_id: str
    trace_id: str
    sender_name: str
    text: str
    card_dict: dict[str, Any] | None
    card_json: str | None
    persisted_row_id: int | None = None


class DesktopRoomAdapter:
    """``ChannelAdapter`` implementation for the Desktop Collaboration Room."""

    channel_type: str = "web"
    capabilities: ChannelCapabilities = DESKTOP_ROOM_CAPABILITIES

    def __init__(
        self,
        store: BotStore,
        event_sink: Callable[[dict[str, Any]], None],
        *,
        context_limit: int = 10,
        context_max_chars: int = 4000,
        account_id: str = "desktop-room",
        chat_id: str = "desktop-room",
    ) -> None:
        self._store = store
        self._event_sink = event_sink
        self._context_limit = max(0, int(context_limit))
        self._context_max_chars = max(0, int(context_max_chars))
        self.account_id = account_id
        self._chat_id = chat_id

        self._on_message: Callable[[InboundEnvelope], Awaitable[None]] | None = None
        self._on_interaction: Callable[[InteractionCallback], Awaitable[None]] | None = None
        self._healthy = False
        self._pending: dict[str, _PendingOutbound] = {}
        self._persisted_traces: dict[str, _PendingOutbound] = {}
        self._trace_bot_ids: dict[str, str] = {}
        self._trace_session_keys: dict[str, str] = {}

    def _emit(self, payload: dict[str, Any]) -> None:
        try:
            self._event_sink(payload)
        except Exception:
            logger.debug("desktop_room event_sink raised", exc_info=True)

    # ------------------------------------------------------- ChannelAdapter

    async def start(
        self,
        on_message: Callable[[InboundEnvelope], Awaitable[None]],
        on_interaction: Callable[[InteractionCallback], Awaitable[None]],
    ) -> None:
        self._on_message = on_message
        self._on_interaction = on_interaction
        self._healthy = True

    async def stop(self) -> None:
        self._healthy = False
        self._on_message = None
        self._on_interaction = None
        self._pending.clear()
        self._persisted_traces.clear()
        self._trace_bot_ids.clear()

    async def health(self) -> ChannelHealth:
        if self._healthy:
            return ChannelHealth(status="healthy", detail="desktop collaboration room active")
        return ChannelHealth(status="disconnected", detail="desktop collaboration room stopped")

    async def send(self, envelope: OutboundEnvelope) -> DeliveryReceipt:
        if envelope.mode in {"update", "delete"} and not envelope.target_message_id:
            return DeliveryReceipt(
                status="permanent_error",
                error=f"{envelope.mode} mode requires target_message_id",
            )

        msg_id = envelope.target_message_id or f"room_{uuid.uuid4().hex[:12]}"
        trace_id = (
            envelope.card.trace_id
            if envelope.card is not None and envelope.card.trace_id
            else (envelope.idempotency_key.split(":", 1)[0] if envelope.idempotency_key else "")
        )
        card_dict = (
            _serialize_card(
                envelope.card,
                session_key=self._trace_session_keys.get(trace_id, ""),
            )
            if envelope.card is not None
            else None
        )
        card_json = (
            json.dumps(card_dict, ensure_ascii=False) if card_dict is not None else None
        )
        text = (
            envelope.text
            if envelope.text is not None
            else (_extract_card_body(envelope.card) if envelope.card is not None else "")
        )
        status_badge = envelope.card.status_badge if envelope.card is not None else ""
        sender_name = envelope.card.title if envelope.card is not None else ""
        is_final = (envelope.card is None) or (status_badge in _FINAL_BADGES)

        if envelope.mode == "delete":
            self._pending.pop(msg_id, None)
            return DeliveryReceipt(status="ok", message_id=msg_id)

        if is_final and envelope.card is not None and trace_id:
            existing = self._persisted_traces.get(trace_id)
            if existing is not None and existing.text == text:
                return DeliveryReceipt(status="ok", message_id=existing.message_id)

        entry = self._pending.get(msg_id)
        if entry is None:
            entry = _PendingOutbound(
                message_id=msg_id,
                trace_id=trace_id,
                sender_name=sender_name,
                text=text,
                card_dict=card_dict,
                card_json=card_json,
            )
            self._pending[msg_id] = entry
        else:
            if trace_id:
                entry.trace_id = trace_id
            if sender_name:
                entry.sender_name = sender_name
            entry.text = text
            entry.card_dict = card_dict
            entry.card_json = card_json

        self._emit(
            {
                "kind": "room_delta",
                "message_id": msg_id,
                "mode": envelope.mode,
                "trace_id": entry.trace_id,
                "bot_id": self._trace_bot_ids.get(entry.trace_id, ""),
                "sender_name": entry.sender_name,
                "text": entry.text,
                "card": entry.card_dict,
                "status": status_badge,
                "is_final": is_final,
            }
        )

        if is_final and entry.persisted_row_id is None:
            self._persist_pending(entry)
            if entry.trace_id and envelope.card is not None:
                self._persisted_traces[entry.trace_id] = entry
                for old_id, old_entry in list(self._pending.items()):
                    if old_id != msg_id and old_entry.trace_id == entry.trace_id:
                        self._pending.pop(old_id, None)

        return DeliveryReceipt(status="ok", message_id=msg_id)

    def _persist_pending(self, entry: _PendingOutbound, *, bot_id: str = "") -> RoomMessageRecord:
        resolved_bot_id = bot_id or self._trace_bot_ids.get(entry.trace_id, "")
        record = self._store.append_room_message(
            source="bot",
            sender_id=resolved_bot_id,
            sender_name=entry.sender_name or resolved_bot_id,
            bot_id=resolved_bot_id,
            text=entry.text,
            trace_id=entry.trace_id,
            card_json=entry.card_json,
        )
        entry.persisted_row_id = record.id
        self._emit({"kind": "room_message", "message": room_message_to_dict(record)})
        return record

    def register_trace_bot(
        self, trace_id: str, bot_id: str, *, session_key: str = ""
    ) -> None:
        """Associate a trace id with its executing bot id (and session key)."""
        if trace_id and bot_id:
            self._trace_bot_ids[trace_id] = bot_id
        if trace_id and session_key:
            self._trace_session_keys[trace_id] = session_key

    def finalize_trace(self, trace_id: str, *, bot_id: str = "") -> list[RoomMessageRecord]:
        """Persist any streamed outbound message for ``trace_id`` not yet committed."""
        already_persisted = self._persisted_traces.pop(trace_id, None) is not None
        matching: list[tuple[str, _PendingOutbound]] = [
            (msg_id, entry)
            for msg_id, entry in list(self._pending.items())
            if entry.trace_id == trace_id
        ]
        for msg_id, _ in matching:
            self._pending.pop(msg_id, None)
        persisted: list[RoomMessageRecord] = []
        if not already_persisted:
            unpersisted = [
                entry
                for _, entry in matching
                if entry.persisted_row_id is None and (entry.text or entry.card_json)
            ]
            if unpersisted:
                persisted.append(self._persist_pending(unpersisted[-1], bot_id=bot_id))
        self._trace_bot_ids.pop(trace_id, None)
        return persisted

    # ------------------------------------------------- Room API for RPC/UI

    def build_shared_context_prefix(
        self,
        limit: int = 10,
        max_chars: int = 4000,
    ) -> str:
        """Format the most recent room messages into a bounded context prefix."""
        eff_limit = max(0, int(limit))
        eff_max_chars = max(0, int(max_chars))
        if eff_limit == 0 or eff_max_chars == 0:
            return ""
        messages = self._store.list_room_messages(limit=eff_limit)
        if not messages:
            return ""

        lines: list[str] = []
        total = len(_CONTEXT_HEADER)
        for msg in reversed(messages):
            body = msg.text.replace("\r", " ").strip()
            if not body:
                continue
            if msg.source == "bot" and msg.bot_id:
                speaker = msg.bot_id
            else:
                speaker = msg.sender_name or msg.bot_id or msg.source
            line = f"- [{msg.source}] {speaker}: {body}"
            cost = len(line) + 1  # preceding newline
            if total + cost > eff_max_chars:
                if not lines:
                    avail = eff_max_chars - total - 1
                    if avail > 3:
                        lines.append(line[: avail - 3] + "...")
                break
            lines.append(line)
            total += cost
        if not lines:
            return ""
        lines.reverse()
        return _CONTEXT_HEADER + "\n" + "\n".join(lines)

    def mirror_external_activity(
        self,
        source: str,
        bot_id: str,
        summary: str,
        *,
        trace_id: str = "",
    ) -> RoomMessageRecord:
        """Record a concise summary of external IM or trigger activity in the room."""
        record = self._store.append_room_message(
            source=source,
            sender_id=bot_id,
            sender_name=bot_id,
            bot_id=bot_id,
            text=summary,
            trace_id=trace_id,
        )
        self._emit({"kind": "room_message", "message": room_message_to_dict(record)})
        return record

    async def submit_user_message(
        self,
        text: str,
        *,
        mentions: Sequence[str] = (),
        default_bot_id: str | None = None,
        sender_uid: str = "desktop-user",
        sender_name: str = "You",
        trace_id: str = "",
        images: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Persist a Desktop user message and dispatch it to targeted bot(s)."""
        resolved_trace = trace_id or uuid.uuid4().hex
        resolved_mentions = _normalize_mentions(text, mentions)
        if not resolved_mentions and default_bot_id:
            resolved_mentions = [default_bot_id.strip().lstrip("@")]

        context_prefix = self.build_shared_context_prefix(
            limit=self._context_limit,
            max_chars=self._context_max_chars,
        )

        record = self._store.append_room_message(
            source="desktop_user",
            sender_id=sender_uid,
            sender_name=sender_name,
            text=text,
            trace_id=resolved_trace,
        )
        self._emit({"kind": "room_message", "message": room_message_to_dict(record)})

        event_id = f"room_in_{uuid.uuid4().hex[:12]}"
        raw_metadata: dict[str, Any] = {
            "desktop_room": True,
            "room_message_id": record.id,
        }
        if context_prefix:
            raw_metadata["room_context_prefix"] = context_prefix

        blocks: list[Any] = [TextBlock(text=text)] if text else []
        for img in images:
            clean = str(img).strip()
            if not clean:
                continue
            if clean.startswith(("data:", "http://", "https://")):
                blocks.append(ImageBlock(url=clean))
            else:
                blocks.append(ImageBlock(file_path=clean))

        envelope = InboundEnvelope(
            event_id=event_id,
            channel_type="web",
            account_id=self.account_id,
            chat_type="group",
            chat_id=self._chat_id,
            sender=ExternalSender(platform_uid=sender_uid, display_name=sender_name),
            message_id=event_id,
            mentions=resolved_mentions,
            content_blocks=blocks,
            raw_metadata=raw_metadata,
            trace_id=resolved_trace,
        )

        if self._on_message is not None:
            await self._on_message(envelope)

        return {
            "ok": True,
            "message_id": record.id,
            "envelope_id": event_id,
            "trace_id": resolved_trace,
            "mentions": resolved_mentions,
            "record": room_message_to_dict(record),
        }

    async def submit_interaction(self, callback: InteractionCallback) -> None:
        """Forward an interactive card callback from the Desktop UI."""
        if self._on_interaction is not None:
            await self._on_interaction(callback)


__all__ = [
    "DESKTOP_ROOM_CAPABILITIES",
    "DesktopRoomAdapter",
    "room_message_to_dict",
]
