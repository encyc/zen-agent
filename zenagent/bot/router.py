"""Message routing, deterministic SessionKey, ACL, rate limiting, and slash commands.

Implements design spec §§5.1, 5.2, and 9 (L1/L2) using pure stdlib + bot contracts.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from zenagent.bot.protocol import InboundEnvelope
from zenagent.bot.spec import BotSpec, ChannelBindingSpec

SlashCommandName = Literal["stop", "new", "status", "model", "help"]
_SLASH_COMMANDS: frozenset[str] = frozenset({"stop", "new", "status", "model", "help"})
_LEADING_MENTION_RE = re.compile(r"^(?:@\S+\s+)+")
_SLASH_RE = re.compile(r"^/([a-zA-Z]+)(?:\s+(.*))?$", re.DOTALL)


@dataclass(frozen=True)
class SlashCommand:
    """Built-in gateway control command intercepted before the LLM queue."""

    name: SlashCommandName
    args: str = ""
    raw: str = ""


@dataclass(frozen=True)
class AclDecision:
    """Outcome of L1 ACL validation for a matched bot."""

    allowed: bool
    reason: str = ""


@dataclass(frozen=True)
class RateLimitDecision:
    """Outcome of sliding-window RPM check."""

    allowed: bool
    scope: Literal["none", "user", "chat"] = "none"
    retry_after_sec: float = 0.0


@dataclass(frozen=True)
class RouteMatch:
    """A matched ``(BotSpec, ChannelBindingSpec)`` with its deterministic session info."""

    spec: BotSpec
    channel: ChannelBindingSpec
    session_key: str
    session_path: Path


# ----------------------------------------------------------- session key utils


def build_scope_key(
    session_scope: Literal["dm", "chat", "thread"],
    envelope: InboundEnvelope,
) -> str:
    """Compute the fifth segment of a deterministic SessionKey (spec §5.2)."""
    if session_scope == "dm":
        return f"dm:{envelope.sender.platform_uid}"
    if session_scope == "chat":
        return f"chat:{envelope.chat_id}"
    # thread scope: in DMs without an explicit thread_id, keep continuity per user.
    if envelope.chat_type == "dm" and not envelope.thread_id:
        return f"dm:{envelope.sender.platform_uid}"
    thread_part = envelope.thread_id or envelope.message_id or envelope.chat_id
    return f"thread:{envelope.chat_id}:{thread_part}"


def build_session_key(
    spec: BotSpec,
    channel: ChannelBindingSpec,
    envelope: InboundEnvelope,
) -> str:
    """Build five-segment ``{tenant_id}:{project_id}:{bot_id}:{channel_id}:{scope_key}``."""
    scope_key = build_scope_key(channel.routing.session_scope, envelope)
    return (
        f"{spec.metadata.tenant_id}:{spec.metadata.project_id}:"
        f"{spec.metadata.id}:{channel.id}:{scope_key}"
    )


def session_transcript_path(
    data_dir: Path | str,
    tenant_id: str,
    bot_id: str,
    session_key: str,
) -> Path:
    """Map ``SessionKey`` to ``{data_dir}/tenants/{tenant_id}/bots/{bot_id}/sessions/{sha256}.jsonl``."""
    digest = hashlib.sha256(session_key.encode("utf-8")).hexdigest()
    return (
        Path(data_dir).expanduser()
        / "tenants"
        / tenant_id
        / "bots"
        / bot_id
        / "sessions"
        / f"{digest}.jsonl"
    )


# ------------------------------------------------------------ slash commands


def parse_slash_command(text: str) -> SlashCommand | None:
    """Detect built-in gateway control commands (``/stop``, ``/new``, ``/status``, ``/model``, ``/help``)."""
    stripped = text.strip()
    if not stripped:
        return None
    cleaned = _LEADING_MENTION_RE.sub("", stripped).strip()
    match = _SLASH_RE.match(cleaned)
    if match is None:
        return None
    cmd = match.group(1).lower()
    if cmd not in _SLASH_COMMANDS:
        return None
    args = (match.group(2) or "").strip()
    return SlashCommand(name=cmd, args=args, raw=cleaned)  # type: ignore[arg-type]


# ------------------------------------------------- prompt injection isolation


def _sanitize_header_field(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").replace("]", ")").replace("[", "(").strip()


def format_prompt_envelope(
    envelope: InboundEnvelope,
    *,
    role: str = "member",
    text: str | None = None,
    include_for_dm: bool = False,
) -> str:
    """Wrap group/thread user text in a structured speaker envelope (spec §9 L2).

    Format: ``[sender=<name/uid>, role=<role>, chat=<chat_id>]\\n<body>``.
    """
    body = envelope.plain_text() if text is None else text.strip()
    if envelope.chat_type == "dm" and not include_for_dm:
        return body
    sender_label = _sanitize_header_field(
        envelope.sender.display_name or envelope.sender.platform_uid or "unknown"
    )
    safe_role = _sanitize_header_field(role or "member")
    safe_chat = _sanitize_header_field(envelope.chat_id or "unknown")
    header = f"[sender={sender_label}, role={safe_role}, chat={safe_chat}]"
    return f"{header}\n{body}" if body else header


# -------------------------------------------------------------- rate limiter


class SlidingWindowRateLimiter:
    """In-memory 60-second sliding-window RPM limiter for users and chats."""

    def __init__(
        self,
        *,
        window_sec: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window_sec = window_sec
        self._clock = clock
        self._buckets: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = deque()
            self._buckets[key] = bucket
            return bucket
        cutoff = now - self._window_sec
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return bucket

    def check_and_record(
        self,
        *,
        bot_id: str,
        user_id: str,
        chat_id: str,
        per_user_rpm: int,
        per_chat_rpm: int,
    ) -> RateLimitDecision:
        """Check both user and chat quotas before recording a hit."""
        now = self._clock()
        user_key = f"{bot_id}:user:{user_id}"
        chat_key = f"{bot_id}:chat:{chat_id}"
        user_bucket = self._prune(user_key, now)
        chat_bucket = self._prune(chat_key, now)

        if per_user_rpm > 0 and len(user_bucket) >= per_user_rpm:
            retry = max(0.0, (user_bucket[0] + self._window_sec) - now)
            return RateLimitDecision(allowed=False, scope="user", retry_after_sec=retry)
        if per_chat_rpm > 0 and len(chat_bucket) >= per_chat_rpm:
            retry = max(0.0, (chat_bucket[0] + self._window_sec) - now)
            return RateLimitDecision(allowed=False, scope="chat", retry_after_sec=retry)

        user_bucket.append(now)
        chat_bucket.append(now)
        return RateLimitDecision(allowed=True)

    def clear(self) -> None:
        self._buckets.clear()


# ----------------------------------------------------------------- BotRouter


def _normalize_mention(token: str) -> str:
    return token.strip().lstrip("@").lower()


def _matches_group_policy(
    spec: BotSpec,
    channel: ChannelBindingSpec,
    envelope: InboundEnvelope,
) -> bool:
    policy = channel.routing.group_policy
    if policy == "all":
        return True
    if policy == "mention_only":
        targets = {spec.metadata.id.lower(), spec.metadata.name.lower()}
        return any(_normalize_mention(m) in targets for m in envelope.mentions)
    if policy == "keyword":
        text = envelope.plain_text().lower()
        return any(kw.lower() in text for kw in channel.routing.keywords if kw)
    return False


class BotRouter:
    """Route inbound envelopes to matching ``BotSpec`` definitions with ACL and RPM checks."""

    def __init__(
        self,
        bots: Iterable[BotSpec] = (),
        *,
        data_dir: Path | str = Path("~/.zenagent/bot"),
        rate_limiter: SlidingWindowRateLimiter | None = None,
    ) -> None:
        self._bots: dict[str, BotSpec] = {}
        self._data_dir = Path(data_dir).expanduser()
        self._rate_limiter = rate_limiter or SlidingWindowRateLimiter()
        for spec in bots:
            self._bots[spec.metadata.id] = spec

    @property
    def rate_limiter(self) -> SlidingWindowRateLimiter:
        return self._rate_limiter

    def register_bot(self, spec: BotSpec) -> None:
        self._bots[spec.metadata.id] = spec

    def remove_bot(self, bot_id: str) -> BotSpec | None:
        return self._bots.pop(bot_id, None)

    def get_bot(self, bot_id: str) -> BotSpec | None:
        return self._bots.get(bot_id)

    def list_bots(self) -> list[BotSpec]:
        return list(self._bots.values())

    def set_bots(self, bots: Iterable[BotSpec]) -> None:
        self._bots = {spec.metadata.id: spec for spec in bots}

    def match(self, envelope: InboundEnvelope) -> list[RouteMatch]:
        """Return all bots matched by account, chat type, and routing policy."""
        if envelope.sender.is_bot:
            return []
        matches: list[RouteMatch] = []
        for spec in self._bots.values():
            for channel in spec.channels:
                if channel.id != envelope.account_id:
                    continue
                if channel.type != envelope.channel_type:
                    continue
                if not self._channel_matches(spec, channel, envelope):
                    continue
                session_key = build_session_key(spec, channel, envelope)
                session_path = session_transcript_path(
                    self._data_dir,
                    spec.metadata.tenant_id,
                    spec.metadata.id,
                    session_key,
                )
                matches.append(
                    RouteMatch(
                        spec=spec,
                        channel=channel,
                        session_key=session_key,
                        session_path=session_path,
                    )
                )
        return matches

    @staticmethod
    def _channel_matches(
        spec: BotSpec,
        channel: ChannelBindingSpec,
        envelope: InboundEnvelope,
    ) -> bool:
        if envelope.chat_type == "dm":
            return channel.routing.dm_policy != "disabled"
        return _matches_group_policy(spec, channel, envelope)

    @staticmethod
    def check_acl(
        spec: BotSpec,
        channel: ChannelBindingSpec,
        envelope: InboundEnvelope,
    ) -> AclDecision:
        """Validate ``allowed_users``, ``allowed_chats``, and ``dm_policy``."""
        acl = spec.governance.acl
        uid = envelope.sender.platform_uid

        if envelope.chat_type == "dm":
            if channel.routing.dm_policy == "disabled":
                return AclDecision(allowed=False, reason="dm_disabled")
            if channel.routing.dm_policy == "allowlist" and uid not in acl.allowed_users:
                return AclDecision(allowed=False, reason="user_not_allowed")
            if channel.routing.dm_policy == "open" and acl.allowed_users and uid not in acl.allowed_users:
                return AclDecision(allowed=False, reason="user_not_allowed")
            return AclDecision(allowed=True)

        if acl.allowed_chats and envelope.chat_id not in acl.allowed_chats:
            return AclDecision(allowed=False, reason="chat_not_allowed")
        if acl.allowed_users and uid not in acl.allowed_users:
            return AclDecision(allowed=False, reason="user_not_allowed")
        return AclDecision(allowed=True)

    def check_rate_limit(self, spec: BotSpec, envelope: InboundEnvelope) -> RateLimitDecision:
        """Check sliding-window per-user and per-chat RPM limits."""
        rl = spec.governance.rate_limit
        return self._rate_limiter.check_and_record(
            bot_id=spec.metadata.id,
            user_id=envelope.sender.platform_uid,
            chat_id=envelope.chat_id,
            per_user_rpm=rl.per_user_rpm,
            per_chat_rpm=rl.per_chat_rpm,
        )


__all__ = [
    "AclDecision",
    "BotRouter",
    "RateLimitDecision",
    "RouteMatch",
    "SlashCommand",
    "SlashCommandName",
    "SlidingWindowRateLimiter",
    "build_scope_key",
    "build_session_key",
    "format_prompt_envelope",
    "parse_slash_command",
    "session_transcript_path",
]
