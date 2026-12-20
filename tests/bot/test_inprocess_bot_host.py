"""Tests for InProcessBotHost and extended ``bot`` RPC protocol (Task 4)."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from zenagent.app.runtime.core import RuntimeOptions
from zenagent.bot.approvals import ApprovalService, LocalControlPlane
from zenagent.bot.channels.base import OptionalDependencyError
from zenagent.bot.gateway import BotSlot, TurnContext
from zenagent.bot.spec import (
    BotCapabilitiesSpec,
    BotMetadata,
    BotRuntimeSpec,
    BotSpec,
    ChannelBindingSpec,
    TriggerDeliverySpec,
    TriggerSpec,
    bot_spec_to_dict,
    save_bot_spec,
)
from zenagent.bot.store import BotStore
from zenagent.cli.rpc.bot_bridge import bot_dispatch
from zenagent.cli.rpc.bot_host import (
    InProcessBotHost,
    boot_bot_host,
    bot_host_for,
    register_bot_host,
)
from zenagent.cli.rpc.host import RpcHost


@contextmanager
def _short_socket_dir() -> Iterator[Path]:
    """AF_UNIX caps path length (~104 bytes); pytest's tmp_path can exceed it."""
    with tempfile.TemporaryDirectory(prefix="zbh-") as name:
        yield Path(name)


def _make_spec(
    bot_id: str,
    *,
    name: str = "Helper",
    enabled: bool = True,
    description: str = "Test bot",
    channels: tuple[ChannelBindingSpec, ...] = (),
    triggers: tuple[TriggerSpec, ...] = (),
) -> BotSpec:
    return BotSpec(
        metadata=BotMetadata(
            id=bot_id,
            name=name,
            enabled=enabled,
            description=description,
        ),
        runtime=BotRuntimeSpec(system_prompt="You are a helpful bot."),
        capabilities=BotCapabilitiesSpec(read_only=True),
        channels=channels,
        triggers=triggers,
    )


class _FakeHost:
    def __init__(self, bot_host: InProcessBotHost | None = None) -> None:
        self.frames: list[dict[str, Any]] = []
        if bot_host is not None:
            register_bot_host(self, bot_host)

    def _send(self, payload: dict[str, Any]) -> None:
        self.frames.append(payload)

    def events(self, kind: str | None = None) -> list[dict[str, Any]]:
        out = [f for f in self.frames if f.get("type") == "bot_event"]
        if kind is not None:
            out = [f for f in out if f.get("kind") == kind]
        return out

    def results(self) -> list[dict[str, Any]]:
        return [f for f in self.frames if f.get("type") == "result"]


async def _call(host: _FakeHost, request: dict[str, Any]) -> dict[str, Any]:
    before = len(host.results())
    await bot_dispatch(host, request, request.get("id", "r1"))
    results = host.results()
    assert len(results) == before + 1
    return results[-1]


async def _noop_slot_factory(spec: BotSpec, session_key: str, session_path: Path) -> BotSlot:
    return BotSlot(
        key=session_key,
        root=session_path.parent,
        project_key=f"{spec.metadata.tenant_id}:{spec.metadata.project_id}",
        session_path=str(session_path),
        bot_id=spec.metadata.id,
    )


async def _echo_turn_runner(ctx: TurnContext) -> None:
    reply = f"echo:{ctx.prompt}"
    await ctx.emit(_SimpleDelta(reply))  # type: ignore[arg-type]


class _SimpleDelta:
    type = "text_delta"

    def __init__(self, delta: str) -> None:
        self.delta = delta


@pytest.mark.asyncio
async def test_auto_start_idle_when_empty_or_all_disabled(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    bots_dir = tmp_path / "bots"
    data_dir = tmp_path / "bot-data"
    bots_dir.mkdir()

    host = InProcessBotHost(
        events.append,
        bots_dir=bots_dir,
        data_dir=data_dir,
        slot_factory=_noop_slot_factory,
        turn_runner=_echo_turn_runner,
    )
    status = await host.auto_start_if_configured()
    assert status["mode"] == "idle"
    assert status["running"] is False

    # Add only disabled bot
    save_bot_spec(_make_spec("disabled-bot", enabled=False), bots_dir)
    status2 = await host.auto_start_if_configured()
    assert status2["mode"] == "idle"
    assert status2["running"] is False

    # Now add an enabled bot -> auto_start starts in_process
    save_bot_spec(_make_spec("active-bot", enabled=True), bots_dir)
    status3 = await host.auto_start_if_configured()
    try:
        assert status3["mode"] == "in_process"
        assert status3["running"] is True
        assert any(e.get("kind") == "engine_status" for e in events)
    finally:
        await host.stop()

    after = host.status_dict()
    assert after["mode"] == "idle"
    assert after["running"] is False


@pytest.mark.asyncio
async def test_external_control_socket_triggers_external_bridge_mode(tmp_path: Path) -> None:
    bots_dir = tmp_path / "bots"
    data_dir = tmp_path / "bot-data"
    bots_dir.mkdir()
    save_bot_spec(_make_spec("active-bot", enabled=True), bots_dir)
    events: list[dict[str, Any]] = []

    with _short_socket_dir() as sock_dir:
        socket_path = sock_dir / "control.sock"
        ext_store = BotStore(tmp_path / "ext.db")
        cp = LocalControlPlane(ApprovalService(ext_store), socket_path=socket_path)
        await cp.start()
        try:
            host = InProcessBotHost(
                events.append,
                bots_dir=bots_dir,
                data_dir=data_dir,
                socket_path=socket_path,
                slot_factory=_noop_slot_factory,
                turn_runner=_echo_turn_runner,
            )
            assert host.is_external_gateway_active() is True
            status = await host.auto_start_if_configured()
            assert status["mode"] == "external_bridge"
            assert status["running"] is True
            assert host._gateway is None  # never starts duplicate gateway

            status_start = await host.start()
            assert status_start["mode"] == "external_bridge"
            assert host._gateway is None
        finally:
            await cp.stop()
            ext_store.close()


@pytest.mark.asyncio
async def test_missing_optional_sdk_marks_channel_without_blocking_room(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bots_dir = tmp_path / "bots"
    data_dir = tmp_path / "bot-data"
    bots_dir.mkdir()
    feishu_ch = ChannelBindingSpec(
        id="feishu-main",
        type="feishu",
        transport="websocket",
        credentials_ref="secret://feishu/app",
    )
    save_bot_spec(_make_spec("ops", enabled=True, channels=(feishu_ch,)), bots_dir)

    import zenagent.cli.rpc.bot_host as bot_host_mod

    def _fake_create_adapter(ch: ChannelBindingSpec, resolver: Any) -> Any:
        if ch.type == "feishu":
            raise OptionalDependencyError("lark_oapi is not installed")
        raise AssertionError(f"unexpected channel {ch.type}")

    monkeypatch.setattr(bot_host_mod, "create_channel_adapter", _fake_create_adapter)

    events: list[dict[str, Any]] = []
    host = InProcessBotHost(
        events.append,
        bots_dir=bots_dir,
        data_dir=data_dir,
        slot_factory=_noop_slot_factory,
        turn_runner=_echo_turn_runner,
    )
    try:
        status = await host.start()
        assert status["mode"] == "in_process"
        assert status["running"] is True
        ch_states = status["channels"]
        assert ch_states["feishu-main"]["status"] == "missing_dependency"
        assert ch_states["desktop-room"]["status"] == "healthy"
        assert any(
            e.get("kind") == "channel_error" and e.get("channel_id") == "feishu-main"
            for e in events
        )
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_crashing_adapter_and_bot_turn_emit_events_without_crashing_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bots_dir = tmp_path / "bots"
    data_dir = tmp_path / "bot-data"
    bots_dir.mkdir()
    bad_ch = ChannelBindingSpec(
        id="bad-ch",
        type="mock",
        transport="memory",
    )
    save_bot_spec(_make_spec("crash-bot", enabled=True, channels=(bad_ch,)), bots_dir)

    class _CrashingAdapter:
        channel_type = "mock"
        account_id = "bad-ch"

        async def start(self, on_message: Any, on_interaction: Any) -> None:
            raise RuntimeError("boom during adapter start")

        async def stop(self) -> None:
            return None

        async def health(self) -> Any:
            raise RuntimeError("boom health")

        async def send(self, envelope: Any) -> Any:
            raise RuntimeError("boom send")

    import zenagent.cli.rpc.bot_host as bot_host_mod

    monkeypatch.setattr(
        bot_host_mod,
        "create_channel_adapter",
        lambda ch, resolver: _CrashingAdapter(),
    )

    async def _crashing_turn(ctx: TurnContext) -> None:
        raise RuntimeError("boom in bot turn")

    events: list[dict[str, Any]] = []
    host = InProcessBotHost(
        events.append,
        bots_dir=bots_dir,
        data_dir=data_dir,
        slot_factory=_noop_slot_factory,
        turn_runner=_crashing_turn,
    )
    try:
        status = await host.start()
        assert status["mode"] == "in_process"
        assert status["channels"]["bad-ch"]["status"] == "error"
        assert any(
            e.get("kind") == "channel_error" and "boom during adapter start" in e.get("error", "")
            for e in events
        )

        # Sending a room message whose turn crashes should NOT raise out of host.room_send
        await host.room_send("hello @crash-bot", default_bot_id="crash-bot")
        await asyncio.sleep(0.15)
        assert any(e.get("kind") == "bot_error" for e in events)
        assert host.status_dict()["running"] is True
        assert host._store is not None
        audits = host._store.query_audit_logs(event_type="turn.failed", limit=10)
        assert len(audits) >= 1
        assert audits[0].bot_id == "crash-bot"
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_secrets_set_writes_0600_and_never_echoes_plaintext(tmp_path: Path) -> None:
    bots_dir = tmp_path / "bots"
    data_dir = tmp_path / "bot-data"
    bots_dir.mkdir()
    events: list[dict[str, Any]] = []
    host = InProcessBotHost(events.append, bots_dir=bots_dir, data_dir=data_dir)
    fake_rpc = _FakeHost(bot_host=host)

    secret_value = "super-secret-token-xyz-999"
    res = await _call(
        fake_rpc,
        {
            "type": "bot",
            "id": "s1",
            "op": "secrets.set",
            "key": "feishu/app_secret",
            "value": secret_value,
        },
    )
    assert res["ok"] is True
    assert res["ref"] == "secret://feishu/app_secret"
    assert secret_value not in json.dumps(res)
    assert secret_value not in json.dumps(events)

    secrets_file = data_dir / "secrets.json"
    assert secrets_file.is_file()
    mode = stat.S_IMODE(os.stat(secrets_file).st_mode)
    assert mode == 0o600
    stored = json.loads(secrets_file.read_text(encoding="utf-8"))
    assert stored["feishu/app_secret"] == secret_value


@pytest.mark.asyncio
async def test_rpc_host_close_stops_inprocess_bot_host(tmp_path: Path) -> None:
    lines: list[str] = []

    async def _eof() -> None:
        return None

    rpc_host = RpcHost(
        initial=None,
        options=RuntimeOptions(root=tmp_path),
        read_line=_eof,
        write_line=lines.append,
    )
    await boot_bot_host(rpc_host)
    bot_host = bot_host_for(rpc_host)
    assert isinstance(bot_host, InProcessBotHost)

    stopped = asyncio.Event()
    orig_stop = bot_host.stop

    async def _wrapped_stop(grace_sec: float = 10.0) -> dict[str, Any]:
        stopped.set()
        return await orig_stop(grace_sec=grace_sec)

    bot_host.stop = _wrapped_stop  # type: ignore[method-assign]
    await rpc_host.close()
    assert stopped.is_set()


def _make_planner_spec() -> BotSpec:
    return _make_spec(
        "planner",
        name="Planner",
        description="Plans tasks",
        triggers=(
            TriggerSpec(
                id="morning",
                type="cron",
                schedule="0 9 * * *",
                prompt="Daily summary",
                deliver_to=TriggerDeliverySpec(
                    channel_id="desktop-room",
                    target_id="desktop-room",
                ),
                enabled=True,
            ),
        ),
    )


def _new_dispatch_host(
    tmp_path: Path, events: list[dict[str, Any]]
) -> tuple[InProcessBotHost, _FakeHost]:
    bots_dir = tmp_path / "bots"
    data_dir = tmp_path / "bot-data"
    bots_dir.mkdir(exist_ok=True)
    inproc = InProcessBotHost(
        events.append,
        bots_dir=bots_dir,
        data_dir=data_dir,
        slot_factory=_noop_slot_factory,
        turn_runner=_echo_turn_runner,
    )
    return inproc, _FakeHost(bot_host=inproc)


@pytest.mark.asyncio
async def test_bots_crud_and_toggle_dispatch(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    inproc, fake_rpc = _new_dispatch_host(tmp_path, events)
    try:
        saved = await _call(
            fake_rpc,
            {
                "type": "bot",
                "id": "1",
                "op": "bots.save",
                "spec": bot_spec_to_dict(_make_planner_spec()),
            },
        )
        assert saved["ok"] is True
        assert saved["bot"]["id"] == "planner"

        listed = await _call(fake_rpc, {"type": "bot", "id": "2", "op": "bots.list"})
        assert listed["ok"] is True
        assert [b["id"] for b in listed["bots"]] == ["planner"]

        toggled_off = await _call(
            fake_rpc,
            {"type": "bot", "id": "3", "op": "bots.toggle", "bot_id": "planner", "enabled": False},
        )
        assert toggled_off["ok"] is True
        assert toggled_off["bot"]["enabled"] is False

        toggled_on = await _call(
            fake_rpc,
            {"type": "bot", "id": "4", "op": "bots.toggle", "bot_id": "planner", "enabled": True},
        )
        assert toggled_on["ok"] is True
        assert toggled_on["bot"]["enabled"] is True

        deleted = await _call(
            fake_rpc,
            {"type": "bot", "id": "5", "op": "bots.delete", "bot_id": "planner"},
        )
        assert deleted["ok"] is True
        assert deleted["deleted"] is True
        listed_after = await _call(fake_rpc, {"type": "bot", "id": "6", "op": "bots.list"})
        assert listed_after["bots"] == []
    finally:
        await inproc.stop()


@pytest.mark.asyncio
async def test_room_and_trigger_dispatch(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    inproc, fake_rpc = _new_dispatch_host(tmp_path, events)
    try:
        await _call(
            fake_rpc,
            {
                "type": "bot",
                "id": "1",
                "op": "bots.save",
                "spec": bot_spec_to_dict(_make_planner_spec()),
            },
        )
        started = await _call(fake_rpc, {"type": "bot", "id": "2", "op": "engine.start"})
        assert started["ok"] is True
        assert started["mode"] == "in_process"

        sent = await _call(
            fake_rpc,
            {
                "type": "bot",
                "id": "3",
                "op": "room.send",
                "text": "hi @planner",
                "default_bot_id": "planner",
            },
        )
        assert sent["ok"] is True
        await asyncio.sleep(0.1)

        history = await _call(fake_rpc, {"type": "bot", "id": "4", "op": "room.history"})
        assert history["ok"] is True
        assert any(
            m["source"] == "desktop_user" and "hi @planner" in m["text"]
            for m in history["messages"]
        )

        trigs = await _call(fake_rpc, {"type": "bot", "id": "5", "op": "triggers.list"})
        assert trigs["ok"] is True
        assert any(t["trigger_id"] == "morning" for t in trigs["triggers"])

        ran = await _call(
            fake_rpc,
            {
                "type": "bot",
                "id": "6",
                "op": "triggers.run_now",
                "bot_id": "planner",
                "trigger_id": "morning",
            },
        )
        assert ran["ok"] is True
        assert ran["bot_id"] == "planner"
        assert ran["trigger_id"] == "morning"

        stopped = await _call(fake_rpc, {"type": "bot", "id": "7", "op": "engine.stop"})
        assert stopped["ok"] is True
        assert stopped["mode"] == "idle"
    finally:
        await inproc.stop()


@pytest.mark.asyncio
async def test_approvals_inprocess_dispatch(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    inproc, fake_rpc = _new_dispatch_host(tmp_path, events)
    try:
        await _call(
            fake_rpc,
            {
                "type": "bot",
                "id": "1",
                "op": "bots.save",
                "spec": bot_spec_to_dict(_make_planner_spec()),
            },
        )
        started = await _call(fake_rpc, {"type": "bot", "id": "2", "op": "engine.start"})
        assert started["ok"] is True

        assert inproc._store is not None
        ticket = inproc._store.create_ticket(
            trace_id="trace_ip",
            session_key="s1",
            bot_id="planner",
            request_id="req_1",
            tool_name="bash",
            args_preview='{"cmd":"echo hi"}',
            risk_level="high",
            allowed_approvers={"roles": ["admin"], "users": ["desktop-user"]},
            channel_target={"channel_id": "desktop-room", "chat_id": "desktop-room"},
            ttl_sec=120,
        )
        appr_list = await _call(
            fake_rpc,
            {"type": "bot", "id": "3", "op": "approvals.list", "state": "pending"},
        )
        assert appr_list["ok"] is True
        assert [t["ticket_id"] for t in appr_list["tickets"]] == [ticket.ticket_id]

        decided = await _call(
            fake_rpc,
            {
                "type": "bot",
                "id": "4",
                "op": "approvals.decide",
                "ticket_id": ticket.ticket_id,
                "decision": "allow",
                "actor_id": "desktop-user",
            },
        )
        assert decided["ok"] is True
        assert decided["result"]["ok"] is True
        row = inproc._store.get_ticket(ticket.ticket_id)
        assert row is not None and row.state == "approved"
        assert any(e.get("kind") == "approval_updated" for e in events)
    finally:
        await inproc.stop()


@pytest.mark.asyncio
async def test_set_secret_corrupt_file_raises_without_wiping(tmp_path: Path) -> None:
    data_dir = tmp_path / "bot-data"
    data_dir.mkdir(parents=True)
    secrets_file = data_dir / "secrets.json"
    secrets_file.write_text("{not valid json", encoding="utf-8")

    host = InProcessBotHost(lambda _: None, bots_dir=tmp_path / "bots", data_dir=data_dir)
    with pytest.raises(ValueError, match="failed to read existing secrets file"):
        host.set_secret("feishu/app_secret", "new-secret")
    assert secrets_file.read_text(encoding="utf-8") == "{not valid json"


@pytest.mark.asyncio
async def test_start_creates_watcher_even_when_bots_dir_missing(tmp_path: Path) -> None:
    missing_bots = tmp_path / "does-not-exist-yet"
    data_dir = tmp_path / "bot-data"
    host = InProcessBotHost(
        lambda _: None,
        bots_dir=missing_bots,
        data_dir=data_dir,
        slot_factory=_noop_slot_factory,
        turn_runner=_echo_turn_runner,
    )
    try:
        status = await host.start()
        assert status["mode"] == "in_process"
        assert host._gateway is not None
        assert host._gateway._spec_watcher is not None
    finally:
        await host.stop()


@pytest.mark.asyncio
async def test_import_scan_and_apply_through_bot_dispatch(tmp_path: Path) -> None:
    bots_dir = tmp_path / "bots"
    data_dir = tmp_path / "bot-data"
    skill_dir = tmp_path / "proj" / "skills" / "sql-helper"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: sql-helper\ndescription: Helps write SQL queries\n---\nWrite SQL.",
        encoding="utf-8",
    )
    bots_dir.mkdir()
    inproc = InProcessBotHost(lambda _: None, bots_dir=bots_dir, data_dir=data_dir)
    fake_rpc = _FakeHost(bot_host=inproc)

    scanned = await _call(
        fake_rpc,
        {
            "type": "bot",
            "id": "i1",
            "op": "import.scan_directory",
            "directory": str(tmp_path / "proj"),
            "use_llm": False,
        },
    )
    assert scanned["ok"] is True
    assert scanned["mode"] == "fallback"
    assert len(scanned["drafts"]) == 1

    applied = await _call(
        fake_rpc,
        {
            "type": "bot",
            "id": "i2",
            "op": "import.apply",
            "drafts": scanned["drafts"],
        },
    )
    assert applied["ok"] is True
    assert applied["count"] == 1
    listed = await _call(fake_rpc, {"type": "bot", "id": "i3", "op": "bots.list"})
    assert len(listed["bots"]) == 1


@pytest.mark.asyncio
async def test_wrap_turn_runner_wraps_default_and_reraises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import zenagent.cli.rpc.bot_host as bot_host_mod

    async def _failing_default(ctx: TurnContext) -> None:
        raise RuntimeError("default runner boom")

    monkeypatch.setattr(bot_host_mod, "_default_turn_runner", _failing_default)

    events: list[dict[str, Any]] = []
    host = InProcessBotHost(
        events.append,
        bots_dir=tmp_path / "bots",
        data_dir=tmp_path / "bot-data",
    )
    wrapped = host._wrap_turn_runner()
    assert wrapped is not None

    fake_ctx = type(
        "_Ctx",
        (),
        {
            "spec": _make_spec("def-bot"),
            "trace_id": "t-def",
            "session_key": "s-def",
        },
    )()
    with pytest.raises(RuntimeError, match="default runner boom"):
        await wrapped(fake_ctx)  # type: ignore[arg-type]

    assert any(
        e.get("kind") == "bot_error"
        and e.get("bot_id") == "def-bot"
        and "default runner boom" in e.get("error", "")
        for e in events
    )


@pytest.mark.asyncio
async def test_cancel_during_gateway_start_cleans_up_resources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import zenagent.cli.rpc.bot_host as bot_host_mod

    bots_dir = tmp_path / "bots"
    data_dir = tmp_path / "bot-data"
    bots_dir.mkdir()
    save_bot_spec(_make_spec("slow-bot", enabled=True), bots_dir)

    entered = asyncio.Event()
    cp_stopped = False
    store_closed = False

    orig_cp_stop = LocalControlPlane.stop
    orig_store_close = BotStore.close

    async def _tracked_cp_stop(self: LocalControlPlane) -> None:
        nonlocal cp_stopped
        cp_stopped = True
        await orig_cp_stop(self)

    def _tracked_store_close(self: BotStore) -> None:
        nonlocal store_closed
        store_closed = True
        orig_store_close(self)

    async def _hanging_gw_start(self: Any) -> None:
        entered.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(LocalControlPlane, "stop", _tracked_cp_stop)
    monkeypatch.setattr(BotStore, "close", _tracked_store_close)
    monkeypatch.setattr(bot_host_mod.BotGateway, "start", _hanging_gw_start)

    with _short_socket_dir() as sock_dir:
        host = InProcessBotHost(
            lambda _: None,
            bots_dir=bots_dir,
            data_dir=data_dir,
            socket_path=sock_dir / "control.sock",
        )
        task = asyncio.create_task(host.auto_start_if_configured())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert cp_stopped is True
        assert store_closed is True
        assert host.mode == "idle"
        assert host._gateway is None
        assert host._store is None
        assert host._control_plane is None

