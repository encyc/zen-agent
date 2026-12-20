"""Tests for Collaboration Room (``DesktopRoomAdapter``, ``room_messages``), peer discovery, and gateway events."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from zenagent.bot.channels.desktop_room import DesktopRoomAdapter
from zenagent.bot.delegation import DelegationContext
from zenagent.bot.gateway import BotGateway, BotSlot, TurnContext
from zenagent.bot.protocol import (
    ChannelAdapter,
    DeliveryTarget,
    ExternalSender,
    InboundEnvelope,
    InteractionCallback,
    TextBlock,
)
from zenagent.bot.spec import BotSpec, load_bot_spec_dict
from zenagent.bot.store import BotStore, RoomMessageRecord
from zenagent.bot.triggers import TriggerEnvelope
from zenagent.events import AgentEvent, AssistantEvent
from zenagent.types import AssistantMessage, Usage


def _text_delta(delta: str) -> AgentEvent:
    return AgentEvent(
        type="message_update",
        assistant_event=AssistantEvent(
            type="text_delta",
            partial=AssistantMessage(
                content=[],
                provider="mock",
                model="mock-1",
                usage=Usage(),
                stop_reason="stop",
                timestamp=0,
            ),
            delta=delta,
        ),
    )


def _make_spec(
    bot_id: str,
    *,
    name: str | None = None,
    description: str = "",
    enabled: bool = True,
    tenant_id: str = "default",
    project_id: str = "default",
    system_prompt: str = "Base prompt.",
    tools_allow: list[str] | None = None,
    tools_deny: list[str] | None = None,
    skills_enabled: bool = False,
    skills_allow: list[str] | None = None,
    channel_id: str = "desktop-room",
    channel_type: str = "web",
    group_policy: str = "mention_only",
    streaming_mode: str = "final_only",
) -> BotSpec:
    doc: dict[str, Any] = {
        "apiVersion": "zenbot/v1",
        "kind": "BotSpec",
        "metadata": {
            "id": bot_id,
            "name": name or bot_id,
            "tenant_id": tenant_id,
            "project_id": project_id,
            "enabled": enabled,
            "description": description,
        },
        "runtime": {
            "system_prompt": system_prompt,
        },
        "capabilities": {
            "read_only": True,
            "tools_allow": tools_allow,
            "tools_deny": tools_deny or [],
            "skills": {
                "enabled": skills_enabled,
                "allow": skills_allow,
            },
        },
        "channels": [
            {
                "id": channel_id,
                "type": channel_type,
                "routing": {
                    "dm_policy": "open",
                    "group_policy": group_policy,
                    "session_scope": "chat",
                },
            }
        ],
        "interaction": {
            "streaming": {
                "mode": streaming_mode,
                "throttle_ms": 0,
                "min_delta_chars": 0,
            }
        },
    }
    return load_bot_spec_dict(doc)


class _FakeAgent:
    def __init__(self, system_prompt: str = "Base prompt.") -> None:
        self.system_prompt = system_prompt
        self.tools: list[Any] = []
        self.messages: list[Any] = []
        self.before_tool_call: Any = None


class _FakeRuntime:
    def __init__(self, system_prompt: str = "Base prompt.") -> None:
        self.agent = _FakeAgent(system_prompt)
        self.gate = None
        self._options = type("_Opts", (), {"read_only": True})()

    async def close(self) -> None:
        return None


def _make_slot_factory(slots_by_bot: dict[str, BotSlot] | None = None):
    async def _factory(spec: BotSpec, session_key: str, session_path: Path) -> BotSlot:
        slot = BotSlot(
            key=session_key,
            root=session_path.parent,
            project_key=f"{spec.metadata.tenant_id}:{spec.metadata.project_id}",
            session_path=str(session_path),
            bot_id=spec.metadata.id,
            runtime=_FakeRuntime(spec.runtime.system_prompt or "Base prompt."),
        )
        if slots_by_bot is not None:
            slots_by_bot[spec.metadata.id] = slot
        return slot

    return _factory


# ------------------------------------------------------------------ store tests


def test_room_messages_persistence_and_500_row_cap(tmp_path: Path) -> None:
    db = tmp_path / "gateway.db"
    with BotStore(db) as store:
        rec = store.append_room_message(
            source="desktop_user",
            sender_id="u1",
            sender_name="Alice",
            text="hello room",
            trace_id="tr-1",
            card_json='{"title":"t"}',
        )
        assert isinstance(rec, RoomMessageRecord)
        assert rec.source == "desktop_user"
        assert rec.sender_name == "Alice"
        assert rec.text == "hello room"
        assert rec.trace_id == "tr-1"
        assert rec.card_json == '{"title":"t"}'

        reply = store.append_room_message(
            source="bot",
            bot_id="bot-a",
            sender_id="bot-a",
            sender_name="Bot A",
            text="hi alice",
            trace_id="tr-1",
            parent_message_id=rec.id,
        )
        assert reply.parent_message_id == rec.id

        # Insert 520 more rows -> capped at 500
        for i in range(520):
            store.append_room_message(
                source="desktop_user",
                sender_id="u1",
                text=f"msg-{i}",
            )

        all_rows = store.list_room_messages(limit=1000)
        assert len(all_rows) == 500
        assert all_rows[0].text == "msg-20"
        assert all_rows[-1].text == "msg-519"

    # Re-open from disk to confirm persistence
    with BotStore(db) as store2:
        last_five = store2.list_room_messages(limit=5)
        assert [r.text for r in last_five] == [
            "msg-515",
            "msg-516",
            "msg-517",
            "msg-518",
            "msg-519",
        ]


# ------------------------------------------------------- DesktopRoomAdapter


def test_desktop_room_adapter_protocol_and_mirror(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    with BotStore(tmp_path / "gw.db") as store:
        adapter = DesktopRoomAdapter(store, events.append)
        assert isinstance(adapter, ChannelAdapter)
        assert adapter.channel_type == "web"
        assert adapter.account_id == "desktop-room"

        mirrored = adapter.mirror_external_activity(
            "feishu", "ops-bot", "Handled alert #42", trace_id="tr-ext"
        )
        assert mirrored.source == "feishu"
        assert mirrored.bot_id == "ops-bot"
        assert mirrored.text == "Handled alert #42"
        assert any(e.get("kind") == "room_message" for e in events)


def test_desktop_room_shared_context_prefix_limits_and_char_cap(tmp_path: Path) -> None:
    with BotStore(tmp_path / "gw.db") as store:
        adapter = DesktopRoomAdapter(store, lambda _e: None, context_limit=10, context_max_chars=4000)
        assert adapter.build_shared_context_prefix() == ""

        for i in range(15):
            store.append_room_message(
                source="desktop_user",
                sender_name="User",
                text=f"turn-{i}",
            )
        prefix = adapter.build_shared_context_prefix(limit=10, max_chars=4000)
        assert "turn-4" not in prefix
        assert "turn-5" in prefix
        assert "turn-14" in prefix

        # Character cap
        store.append_room_message(
            source="bot",
            bot_id="bot-a",
            text="X" * 5000,
        )
        capped = adapter.build_shared_context_prefix(limit=10, max_chars=4000)
        assert len(capped) <= 4000


def test_desktop_room_routing_mentions_and_default_bot(tmp_path: Path) -> None:
    async def _run() -> None:
        events: list[dict[str, Any]] = []
        seen: list[tuple[str, str]] = []
        bot_a = _make_spec("bot-a", name="Bot A")
        bot_b = _make_spec("bot-b", name="Bot B")

        async def _runner(ctx: TurnContext) -> None:
            seen.append((ctx.spec.metadata.id, ctx.prompt))
            await ctx.throttler.on_event(_text_delta(f"reply from {ctx.spec.metadata.id}"))
            await ctx.throttler.on_event(AgentEvent(type="agent_end", termination="completed"))

        with BotStore(tmp_path / "gw.db") as store:
            room = DesktopRoomAdapter(store, events.append)
            gw = BotGateway(
                [bot_a, bot_b],
                store=store,
                data_dir=tmp_path,
                slot_factory=_make_slot_factory(),
                turn_runner=_runner,
                event_listener=events.append,
            )
            gw.disable_triggers()
            gw.register_adapter(room)
            await gw.start()
            try:
                # Route explicit @bot-a mention
                res_a = await room.submit_user_message(
                    "@bot-a check status", mentions=["bot-a"]
                )
                assert res_a["ok"] is True
                await _wait_until(lambda: len(seen) >= 1)
                assert seen[0][0] == "bot-a"
                assert "check status" in seen[0][1]

                # Wait for reply persistence and verify no duplicate final message
                await _wait_until(
                    lambda: any(
                        m.source == "bot" and "reply from bot-a" in m.text
                        for m in store.list_room_messages()
                    )
                )
                bot_a_replies = [
                    m
                    for m in store.list_room_messages()
                    if m.source == "bot" and m.bot_id == "bot-a" and "reply from bot-a" in m.text
                ]
                assert len(bot_a_replies) == 1
                bot_a_events = [
                    e
                    for e in events
                    if e.get("kind") == "room_message"
                    and e.get("message", {}).get("source") == "bot"
                    and e.get("message", {}).get("bot_id") == "bot-a"
                ]
                assert len(bot_a_events) == 1

                # Route unmentioned message to default_bot_id
                await room.submit_user_message(
                    "follow up without mention", default_bot_id="bot-a"
                )
                await _wait_until(lambda: len(seen) >= 2)
                assert seen[1][0] == "bot-a"

                # Route to @bot-b parsed from text; bot-b should receive shared context prefix
                await room.submit_user_message("@bot-b summarize what happened")
                await _wait_until(lambda: len(seen) >= 3)
                assert seen[2][0] == "bot-b"
                assert "check status" in seen[2][1]
                assert "reply from bot-a" in seen[2][1]
                assert "Shared Collaboration Room Context" in seen[2][1]
            finally:
                await gw.stop()

    asyncio.run(_run())


def test_trigger_and_external_sessions_isolated_from_room_context(tmp_path: Path) -> None:
    async def _run() -> None:
        prompts: dict[str, str] = {}
        bot_a = _make_spec("bot-a", name="Bot A")

        async def _runner(ctx: TurnContext) -> None:
            prompts[ctx.session_key] = ctx.prompt

        with BotStore(tmp_path / "gw.db") as store:
            room = DesktopRoomAdapter(store, lambda _e: None)
            store.append_room_message(
                source="desktop_user",
                sender_name="Alice",
                text="SECRET_ROOM_ONLY_CONTEXT",
            )
            gw = BotGateway(
                [bot_a],
                store=store,
                data_dir=tmp_path,
                slot_factory=_make_slot_factory(),
                turn_runner=_runner,
            )
            gw.disable_triggers()
            gw.register_adapter(room)
            await gw.start()
            try:
                trig = TriggerEnvelope(
                    trigger_id="daily",
                    origin="cron",
                    bot_id="bot-a",
                    tenant_id="default",
                    project_id="default",
                    prompt="run daily report",
                    deliver_to=DeliveryTarget(channel_id="desktop-room", chat_id="ops"),
                    idempotency_key="daily:2026-12-20",
                    unattended_policy="read_only",
                )
                outcome = await gw.handle_trigger(trig)
                assert outcome == "completed"
                assert prompts
                for prompt in prompts.values():
                    assert "SECRET_ROOM_ONLY_CONTEXT" not in prompt

                # External (non-room) inbound message on same channel
                ext_env = InboundEnvelope(
                    event_id="ext-1",
                    channel_type="web",
                    account_id="desktop-room",
                    chat_type="dm",
                    chat_id="external-dm",
                    sender=ExternalSender(platform_uid="ext-user", display_name="Ext"),
                    content_blocks=[TextBlock(text="hello from outside")],
                )
                await gw.handle_inbound(ext_env)
                await _wait_until(lambda: len(prompts) >= 2)
                ext_prompts = [p for p in prompts.values() if "hello from outside" in p]
                assert ext_prompts
                assert "SECRET_ROOM_ONLY_CONTEXT" not in ext_prompts[0]
            finally:
                await gw.stop()

    asyncio.run(_run())


# ----------------------------------------- peer discovery & gateway events


def test_gateway_injects_peer_roster_and_emits_events(tmp_path: Path) -> None:
    async def _run() -> None:
        events: list[dict[str, Any]] = []
        slots: dict[str, BotSlot] = {}

        planner = _make_spec(
            "planner",
            name="Planner",
            description="Coordinates tasks",
            tools_allow=["read", "delegate_to_bot"],
        )
        reviewer = _make_spec(
            "reviewer",
            name="Code Reviewer",
            description="Audits Python diffs",
            skills_enabled=True,
            skills_allow=["code-review", "pytest"],
            tools_deny=["delegate_to_bot"],
        )
        disabled_bot = _make_spec(
            "retired",
            name="Retired Bot",
            description="Should not appear",
            enabled=False,
        )

        async def _runner(ctx: TurnContext) -> None:
            await ctx.throttler.on_event(_text_delta("ok"))
            await ctx.throttler.on_event(AgentEvent(type="agent_end", termination="completed"))

        with BotStore(tmp_path / "gw.db") as store:
            room = DesktopRoomAdapter(store, events.append)
            gw = BotGateway(
                [planner, reviewer, disabled_bot],
                store=store,
                data_dir=tmp_path,
                slot_factory=_make_slot_factory(slots),
                turn_runner=_runner,
                event_listener=events.append,
            )
            gw.disable_triggers()
            gw.register_adapter(room)
            await gw.start()
            try:
                await room.submit_user_message("@planner plan the release")
                await _wait_until(lambda: "planner" in slots)

                planner_prompt = slots["planner"].runtime.agent.system_prompt
                assert "reviewer" in planner_prompt
                assert "Code Reviewer" in planner_prompt
                assert "Audits Python diffs" in planner_prompt
                assert "code-review" in planner_prompt
                assert "retired" not in planner_prompt

                # Wait for turn completion so bot_state idle is emitted
                await _wait_until(
                    lambda: any(
                        e.get("kind") == "bot_state"
                        and e.get("bot_id") == "planner"
                        and e.get("state") == "idle"
                        for e in events
                    )
                )
                assert any(
                    e.get("kind") == "bot_state"
                    and e.get("bot_id") == "planner"
                    and e.get("state") == "running"
                    for e in events
                )

                # Trigger reviewer (delegate_to_bot denied) -> NO peer roster injected
                await room.submit_user_message("@reviewer check this")
                await _wait_until(lambda: "reviewer" in slots)
                reviewer_prompt = slots["reviewer"].runtime.agent.system_prompt
                assert "planner" not in reviewer_prompt
                assert "Coordinates tasks" not in reviewer_prompt

                # Delegated turn emits delegation_event
                res = await gw.run_delegated_turn(
                    target_spec=reviewer,
                    parent_spec=planner,
                    prompt="review PR #1",
                    session_key="default:default:reviewer:delegation:test",
                    ctx=DelegationContext(
                        trace_id="tr-del",
                        root_session_key="root",
                        call_chain=("planner",),
                        max_hops=3,
                        deadline_monotonic=asyncio.get_running_loop().time() + 30.0,
                        remaining_token_budget=1000,
                    ),
                    timeout_sec=10.0,
                    token_budget=500,
                )
                assert res["status"] == "ok"
                del_events = [e for e in events if e.get("kind") == "delegation_event"]
                assert any(e.get("status") == "started" for e in del_events)
                assert any(
                    e.get("status") == "ok"
                    and e.get("parent_bot_id") == "planner"
                    and e.get("target_bot_id") == "reviewer"
                    for e in del_events
                )

                # channel_health emitted during status()
                await gw.status()
                assert any(
                    e.get("kind") == "channel_health"
                    and e.get("account_id") == "desktop-room"
                    for e in events
                )
            finally:
                await gw.stop()

    asyncio.run(_run())


async def _wait_until(predicate: Any, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not met before timeout")


def test_chunked_mode_dedups_final_room_message(tmp_path: Path) -> None:
    async def _run() -> None:
        events: list[dict[str, Any]] = []
        bot = _make_spec("chunk-bot", name="Chunk Bot", streaming_mode="chunked")

        async def _runner(ctx: TurnContext) -> None:
            await ctx.throttler.on_event(_text_delta("part 1 "))
            await ctx.throttler.on_event(_text_delta("part 2"))
            await ctx.throttler.on_event(AgentEvent(type="agent_end", termination="completed"))

        with BotStore(tmp_path / "gw.db") as store:
            room = DesktopRoomAdapter(store, events.append)
            gw = BotGateway(
                [bot],
                store=store,
                data_dir=tmp_path,
                slot_factory=_make_slot_factory(),
                turn_runner=_runner,
                event_listener=events.append,
            )
            gw.disable_triggers()
            gw.register_adapter(room)
            await gw.start()
            try:
                await room.submit_user_message("@chunk-bot go")
                await _wait_until(
                    lambda: any(
                        e.get("kind") == "bot_state" and e.get("state") == "idle"
                        for e in events
                    )
                )
                bot_msgs = [m for m in store.list_room_messages() if m.source == "bot"]
                assert len(bot_msgs) == 1
                assert "part 1 part 2" in bot_msgs[0].text
                assert not room._pending
                assert not room._persisted_traces
            finally:
                await gw.stop()

    asyncio.run(_run())


def test_gateway_approval_updated_payload_and_rejection(tmp_path: Path) -> None:
    async def _run() -> None:
        events: list[dict[str, Any]] = []
        bot = _make_spec("ops-bot", name="Ops Bot")
        with BotStore(tmp_path / "gw.db") as store:
            room = DesktopRoomAdapter(store, events.append)
            gw = BotGateway(
                [bot],
                store=store,
                data_dir=tmp_path,
                event_listener=events.append,
            )
            gw.disable_triggers()
            gw.register_adapter(room)
            await gw.start()
            try:
                ticket = store.create_ticket(
                    trace_id="tr-app",
                    session_key="s1",
                    bot_id="ops-bot",
                    request_id="req-1",
                    tool_name="bash",
                    args_preview="ls",
                    risk_level="high",
                    allowed_approvers={"users": ["admin-1"], "roles": []},
                    channel_target={"channel_id": "desktop-room", "chat_id": "desktop-room"},
                )

                # Unauthorized actor -> no approval_updated event
                bad_cb = InteractionCallback(
                    callback_id="cb-bad",
                    channel_type="web",
                    account_id="desktop-room",
                    chat_id="desktop-room",
                    message_id="m1",
                    actor=ExternalSender(platform_uid="stranger"),
                    action_type="approval.allow",
                    payload={"ticket_id": ticket.ticket_id, "nonce": ticket.nonce},
                )
                await gw.handle_interaction(bad_cb)
                assert not [e for e in events if e.get("kind") == "approval_updated"]

                # Payload-only ticket_id/nonce with authorized actor -> emits approval_updated
                good_cb = InteractionCallback(
                    callback_id="cb-good",
                    channel_type="web",
                    account_id="desktop-room",
                    chat_id="desktop-room",
                    message_id="m1",
                    actor=ExternalSender(platform_uid="admin-1"),
                    action_type="approval.allow",
                    payload={"ticket_id": ticket.ticket_id, "nonce": ticket.nonce},
                )
                await gw.handle_interaction(good_cb)
                updated = [e for e in events if e.get("kind") == "approval_updated"]
                assert len(updated) == 1
                assert updated[0]["ticket_id"] == ticket.ticket_id
                assert updated[0]["bot_id"] == "ops-bot"
                assert updated[0]["state"] == "approved"
                assert updated[0]["decided_by"] == "admin-1"
            finally:
                await gw.stop()

    asyncio.run(_run())


def test_gateway_finalize_trace_failure_still_cleans_up_slot(tmp_path: Path) -> None:
    async def _run() -> None:
        events: list[dict[str, Any]] = []
        slots: dict[str, BotSlot] = {}
        bot = _make_spec("safe-bot", name="Safe Bot")

        async def _runner(ctx: TurnContext) -> None:
            await ctx.throttler.on_event(_text_delta("hello"))
            await ctx.throttler.on_event(AgentEvent(type="agent_end", termination="completed"))

        with BotStore(tmp_path / "gw.db") as store:
            room = DesktopRoomAdapter(store, events.append)

            def _boom(_trace_id: str, *, bot_id: str = "") -> list[RoomMessageRecord]:
                raise RuntimeError("boom in finalize_trace")

            room.finalize_trace = _boom  # type: ignore[method-assign]
            gw = BotGateway(
                [bot],
                store=store,
                data_dir=tmp_path,
                slot_factory=_make_slot_factory(slots),
                turn_runner=_runner,
                event_listener=events.append,
            )
            gw.disable_triggers()
            gw.register_adapter(room)
            await gw.start()
            try:
                await room.submit_user_message("@safe-bot hi")
                await _wait_until(
                    lambda: any(
                        e.get("kind") == "bot_state"
                        and e.get("bot_id") == "safe-bot"
                        and e.get("state") == "idle"
                        for e in events
                    )
                )
                assert slots["safe-bot"].busy is False
            finally:
                await gw.stop()

    asyncio.run(_run())
