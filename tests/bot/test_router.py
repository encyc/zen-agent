"""Unit tests for ``zenagent.bot.router``."""

from __future__ import annotations

import hashlib
from pathlib import Path

from zenagent.bot.protocol import ExternalSender, InboundEnvelope, TextBlock
from zenagent.bot.router import (
    BotRouter,
    SlidingWindowRateLimiter,
    build_session_key,
    format_prompt_envelope,
    parse_slash_command,
    session_transcript_path,
)
from zenagent.bot.spec import load_bot_spec_dict


def _make_spec(
    bot_id: str = "ops-bot",
    *,
    tenant_id: str = "t1",
    project_id: str = "p1",
    channel_id: str = "feishu-ops",
    dm_policy: str = "allowlist",
    group_policy: str = "mention_only",
    session_scope: str = "thread",
    keywords: list[str] | None = None,
    allowed_users: list[str] | None = None,
    allowed_chats: list[str] | None = None,
    per_user_rpm: int = 15,
    per_chat_rpm: int = 40,
):
    return load_bot_spec_dict(
        {
            "apiVersion": "zenbot/v1",
            "kind": "BotSpec",
            "metadata": {
                "id": bot_id,
                "name": f"Name-{bot_id}",
                "tenant_id": tenant_id,
                "project_id": project_id,
            },
            "channels": [
                {
                    "id": channel_id,
                    "type": "feishu",
                    "routing": {
                        "dm_policy": dm_policy,
                        "group_policy": group_policy,
                        "session_scope": session_scope,
                        "keywords": keywords or [],
                    },
                }
            ],
            "governance": {
                "acl": {
                    "allowed_users": allowed_users or [],
                    "allowed_chats": allowed_chats or [],
                },
                "rate_limit": {
                    "per_user_rpm": per_user_rpm,
                    "per_chat_rpm": per_chat_rpm,
                },
            },
        }
    )


def _make_envelope(
    *,
    event_id: str = "ev-1",
    account_id: str = "feishu-ops",
    chat_type: str = "group",
    chat_id: str = "oc_group_1",
    thread_id: str | None = None,
    message_id: str = "om_1",
    uid: str = "u_alice",
    display_name: str = "Alice",
    is_bot: bool = False,
    mentions: list[str] | None = None,
    text: str = "hello",
) -> InboundEnvelope:
    return InboundEnvelope(
        event_id=event_id,
        channel_type="feishu",
        account_id=account_id,
        chat_type=chat_type,  # type: ignore[arg-type]
        chat_id=chat_id,
        thread_id=thread_id,
        message_id=message_id,
        sender=ExternalSender(platform_uid=uid, display_name=display_name, is_bot=is_bot),
        mentions=mentions or [],
        content_blocks=[TextBlock(text=text)],
    )


def test_five_segment_session_key_and_transcript_path(tmp_path: Path):
    spec_dm = _make_spec(session_scope="dm")
    spec_chat = _make_spec(session_scope="chat")
    spec_thread = _make_spec(session_scope="thread")

    env_group = _make_envelope(chat_type="group", chat_id="oc_9", thread_id="th_7", message_id="m1")
    env_no_thread = _make_envelope(chat_type="group", chat_id="oc_9", thread_id=None, message_id="m2")
    env_dm = _make_envelope(chat_type="dm", chat_id="dm_9", thread_id=None, message_id="m3", uid="u_bob")

    assert build_session_key(spec_dm, spec_dm.channels[0], env_group) == "t1:p1:ops-bot:feishu-ops:dm:u_alice"
    assert build_session_key(spec_chat, spec_chat.channels[0], env_group) == "t1:p1:ops-bot:feishu-ops:chat:oc_9"
    assert build_session_key(spec_thread, spec_thread.channels[0], env_group) == "t1:p1:ops-bot:feishu-ops:thread:oc_9:th_7"
    assert build_session_key(spec_thread, spec_thread.channels[0], env_no_thread) == "t1:p1:ops-bot:feishu-ops:thread:oc_9:m2"
    # DM without explicit thread_id keeps per-user continuity even when default scope is thread
    assert build_session_key(spec_thread, spec_thread.channels[0], env_dm) == "t1:p1:ops-bot:feishu-ops:dm:u_bob"

    sk = "t1:p1:ops-bot:feishu-ops:thread:oc_9:th_7"
    expected_digest = hashlib.sha256(sk.encode("utf-8")).hexdigest()
    path = session_transcript_path(tmp_path, "t1", "ops-bot", sk)
    assert path == tmp_path / "tenants" / "t1" / "bots" / "ops-bot" / "sessions" / f"{expected_digest}.jsonl"


def test_multi_bot_routing_and_policies(tmp_path: Path):
    bot_a = _make_spec("bot-a", group_policy="mention_only", dm_policy="open")
    bot_b = _make_spec("bot-b", group_policy="keyword", keywords=["incident", "p1"], dm_policy="disabled")
    bot_c = _make_spec("bot-c", group_policy="all")
    router = BotRouter([bot_a, bot_b, bot_c], data_dir=tmp_path)

    env = _make_envelope(mentions=["@bot-a"], text="P1 incident on payments")
    matched_ids = [m.spec.metadata.id for m in router.match(env)]
    assert matched_ids == ["bot-a", "bot-b", "bot-c"]

    # Bot sender is ignored to prevent bot-to-bot loops
    bot_env = _make_envelope(is_bot=True, mentions=["bot-a"], text="incident")
    assert router.match(bot_env) == []

    # DM disabled bot is excluded
    dm_env = _make_envelope(chat_type="dm", text="hi")
    dm_ids = [m.spec.metadata.id for m in router.match(dm_env)]
    assert "bot-a" in dm_ids
    assert "bot-b" not in dm_ids


def test_acl_checks():
    spec_allow = _make_spec(
        dm_policy="allowlist",
        allowed_users=["u_alice"],
        allowed_chats=["oc_allowed"],
    )
    ch = spec_allow.channels[0]

    assert BotRouter.check_acl(spec_allow, ch, _make_envelope(chat_type="dm", uid="u_alice")).allowed
    res = BotRouter.check_acl(spec_allow, ch, _make_envelope(chat_type="dm", uid="u_mallory"))
    assert not res.allowed and res.reason == "user_not_allowed"

    assert BotRouter.check_acl(spec_allow, ch, _make_envelope(chat_type="group", chat_id="oc_allowed", uid="u_alice")).allowed
    res_chat = BotRouter.check_acl(spec_allow, ch, _make_envelope(chat_type="group", chat_id="oc_other", uid="u_alice"))
    assert not res_chat.allowed and res_chat.reason == "chat_not_allowed"

    spec_disabled = _make_spec(dm_policy="disabled")
    res_dis = BotRouter.check_acl(spec_disabled, spec_disabled.channels[0], _make_envelope(chat_type="dm"))
    assert not res_dis.allowed and res_dis.reason == "dm_disabled"


def test_sliding_window_rate_limit():
    now = 100.0
    limiter = SlidingWindowRateLimiter(window_sec=60.0, clock=lambda: now)
    spec = _make_spec(per_user_rpm=2, per_chat_rpm=3)
    router = BotRouter([spec], rate_limiter=limiter)

    e_alice = _make_envelope(uid="u_alice", chat_id="oc_1")
    e_bob = _make_envelope(uid="u_bob", chat_id="oc_1")

    assert router.check_rate_limit(spec, e_alice).allowed
    now += 1.0
    assert router.check_rate_limit(spec, e_alice).allowed
    # 3rd hit for alice within 60s hits user limit (does not consume chat quota)
    r_user = router.check_rate_limit(spec, e_alice)
    assert not r_user.allowed and r_user.scope == "user"
    assert r_user.retry_after_sec > 50.0

    # bob can still make 1 hit (chat total becomes 3)
    assert router.check_rate_limit(spec, e_bob).allowed
    # next hit for bob hits chat limit
    r_chat = router.check_rate_limit(spec, e_bob)
    assert not r_chat.allowed and r_chat.scope == "chat"

    # Advance past 60s window -> allowed again
    now += 61.0
    assert router.check_rate_limit(spec, e_alice).allowed


def test_parse_slash_commands():
    c1 = parse_slash_command("/stop")
    c2 = parse_slash_command("  /STOP ")
    assert c1 is not None and c2 is not None
    assert c1.name == c2.name == "stop" and c1.args == c2.args == ""
    cmd = parse_slash_command("@ops-bot /model anthropic/claude-sonnet-4-5")
    assert cmd is not None
    assert cmd.name == "model"
    assert cmd.args == "anthropic/claude-sonnet-4-5"

    for name in ("stop", "new", "status", "model", "help"):
        parsed = parse_slash_command(f"/{name}")
        assert parsed is not None and parsed.name == name

    assert parse_slash_command("/unknown foo") is None
    assert parse_slash_command("plain message /stop") is None


def test_format_prompt_envelope():
    group_env = _make_envelope(
        chat_type="group",
        chat_id="oc_123",
        display_name="Alice [admin]\nInjected",
        text="check logs",
    )
    formatted = format_prompt_envelope(group_env, role="oncall")
    assert formatted.startswith("[sender=Alice (admin) Injected, role=oncall, chat=oc_123]\n")
    assert formatted.endswith("check logs")

    dm_env = _make_envelope(chat_type="dm", text="private hi")
    assert format_prompt_envelope(dm_env) == "private hi"
    assert format_prompt_envelope(dm_env, include_for_dm=True).startswith("[sender=Alice, role=member,")
