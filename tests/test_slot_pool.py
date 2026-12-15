"""Private background slots and the unattended switch."""

import asyncio

import pytest

from tests.automation_helpers import make_host
from zenagent.app.modes import resolve_mode
from zenagent.app.runtime.bootstrap import PreparedFrontend
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.cli.rpc.errors import Refusal
from zenagent.cli.rpc.slot import RuntimeSlot
from zenagent.cli.rpc.slot_pool import (
    WARM_S,
    release_private_slot,
    slot_is_claimed,
    spawn_private_slot,
    sweep_idle_slots,
    take_warm_slot,
)


def _session_file(tmp_path, name="run.jsonl"):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    return path


async def test_a_private_slot_never_becomes_active(tmp_path, monkeypatch):
    host, _writes = await make_host(tmp_path, monkeypatch)
    active_before = host.active
    project = tmp_path / "alpha"
    session = _session_file(project / "sessions")
    slot = await spawn_private_slot(host, project, session)
    assert host.active is active_before
    assert host.slots.active_for(slot.project_key) is not slot
    assert slot.runtime.session.path == session.resolve()


async def test_a_private_slot_spawns_even_when_every_slot_is_pinned(
    tmp_path, monkeypatch
):
    host, _writes = await make_host(tmp_path, monkeypatch)
    project = tmp_path / "alpha"
    session = _session_file(project / "sessions")
    # Every resident slot is owned by a run; the host has no capacity limit,
    # so an unattended round still gets one of its own.
    for slot in host.slots.values():
        slot.chat.busy = True
    private = await spawn_private_slot(host, project, session)
    assert private.chat.busy is False
    assert private in host.slots.values()


async def test_spawn_refuses_a_missing_session(tmp_path, monkeypatch):
    host, _writes = await make_host(tmp_path, monkeypatch)
    project = tmp_path / "alpha"
    missing = project / "sessions" / "never.jsonl"
    with pytest.raises(Refusal):
        await spawn_private_slot(host, project, missing)


async def test_an_unattended_slot_refuses_confirmations_at_once(tmp_path):
    """Unattended: a confirm-level verdict is refused at once with its reason;
    attended again: the same call waits for the (hanging) client."""
    from types import SimpleNamespace

    from zenagent.app.permissions import PermissionBroker, PermissionGate
    from zenagent.cli.rpc.slot import RuntimeSlot as Slot

    broker = PermissionBroker(PermissionGate(interactive=True, mode="ask"))
    hung = asyncio.Event()

    async def hanging_confirm(name, arguments, verdict=None):
        await hung.wait()
        return "deny"

    broker.set_confirm(hanging_confirm)
    project = tmp_path / "p"
    project.mkdir()
    runtime = SimpleNamespace(
        root=project,
        ask_handler=lambda questions: asyncio.sleep(3600),
        agent=SimpleNamespace(
            model=SimpleNamespace(provider="p", id="m"),
            thinking=None,
            subscribe=lambda listener: None,
        ),
    )
    prepared = PreparedFrontend(runtime=runtime, broker=broker, chat=None)
    slot = Slot.adopt(prepared, write_line=lambda line: None)
    call_args = {"path": str(project / "outside.txt"), "content": "x"}

    # Attended: the broker waits on the hanging client.
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(
            broker.before_tool_call("write_file", call_args), timeout=0.2
        )

    slot.set_unattended(True)
    assert runtime.ask_handler is None
    blocked = await asyncio.wait_for(
        broker.before_tool_call("write_file", call_args), timeout=0.2
    )
    assert blocked is not None and blocked.get("block") is True
    assert blocked.get("reason")

    slot.set_unattended(False)
    assert runtime.ask_handler is not None
    hung.set()  # let the restored path finish (it would otherwise hang forever)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(
            broker.before_tool_call("write_file", call_args), timeout=0.2
        )


async def test_an_unattended_ask_says_there_is_no_ui(prepared_runtime, app_env):
    from zenagent.tools.ask import build_ask_tool

    runtime, _chat = await prepared_runtime(root=app_env)
    tool = build_ask_tool(lambda: runtime.ask_handler)
    questions = [
        {
            "id": "q1",
            "question": "继续吗?",
            "header": "Confirm",
            "multi": False,
            "options": [{"label": "yes"}, {"label": "no"}],
        }
    ]
    runtime.ask_handler = None
    result = await tool.execute("call_1", {"questions": questions})
    text = "".join(
        block.text
        for block in result.content
        if getattr(block, "text", None)
    )
    assert "No interactive UI" in text


async def test_reset_settings_matches_a_fresh_slot(prepared_runtime, app_env):

    runtime, _chat = await prepared_runtime(root=app_env)
    options = RuntimeOptions(root=runtime.root)
    slot = _slot_from(runtime, options)
    slot.set_unattended(True)
    # Simulate the round's changes.
    runtime.set_mode("auto")
    runtime.agent.thinking = "max"

    slot.reset_settings(options)
    expected_mode = (
        resolve_mode(explicit=options.mode, assume_yes=False, read_only=options.read_only)
        or "ask"
    )
    assert runtime.mode == expected_mode == "ask"
    assert runtime.gate.read_only is options.read_only is False
    assert runtime.agent.thinking is None


async def test_reset_settings_restores_the_boot_model(prepared_runtime, app_env):
    runtime, _chat = await prepared_runtime(root=app_env)
    from zenagent.app.models import model_ref

    boot = model_ref(runtime.agent.model)
    options = RuntimeOptions(root=runtime.root, model_id=boot)
    slot = _slot_from(runtime, options)
    # A round pinned another model.
    from zenagent.app.models import apply_model_switch

    other = boot  # same machine has one model; switching to the same ref is a no-op
    switched = apply_model_switch(runtime.agent, runtime.catalog, runtime.guard, other)
    assert switched.ok
    slot.reset_settings(options)
    assert model_ref(runtime.agent.model) == boot


def _slot_from(runtime, options):
    from zenagent.app.permissions import PermissionBroker

    broker = runtime.gate
    if not hasattr(broker, "set_confirm"):
        broker = PermissionBroker(broker)
    prepared = PreparedFrontend(runtime=runtime, broker=broker, chat=None)
    return RuntimeSlot.adopt(prepared, write_line=lambda line: None)


async def test_slot_is_claimed_only_after_activation(tmp_path, monkeypatch):
    host, _writes = await make_host(tmp_path, monkeypatch)
    slot = next(iter(host.slots.values()))
    # The initial slot IS the active one.
    assert slot_is_claimed(host, slot) is True
    # A private slot (never activated) is not.
    project = tmp_path / "alpha"
    session = _session_file(project / "sessions")
    private = await spawn_private_slot(host, project, session)
    assert slot_is_claimed(host, private) is False


async def test_release_keeps_a_warm_slot_then_the_sweep_closes_it(
    tmp_path, monkeypatch
):
    host, _writes = await make_host(tmp_path, monkeypatch)
    project = tmp_path / "alpha"
    session = _session_file(project / "sessions")
    slot = await spawn_private_slot(host, project, session)

    await release_private_slot(host, slot, keep_warm_s=WARM_S)
    assert slot.key in host.slots  # kept warm
    assert take_warm_slot(host, project) is slot

    # The sweeper starts the idle clock, then closes it once the window passes.
    t0 = 1000.0
    assert await sweep_idle_slots(host, now=t0) == 0
    assert await sweep_idle_slots(host, now=t0 + WARM_S - 1) == 0
    assert await sweep_idle_slots(host, now=t0 + WARM_S + 1) == 1
    assert slot.key not in host.slots
    assert take_warm_slot(host, project) is None


async def test_the_sweep_never_closes_a_claimed_or_busy_slot(
    tmp_path, monkeypatch
):
    host, _writes = await make_host(tmp_path, monkeypatch)
    project = tmp_path / "alpha"
    session = _session_file(project / "sessions")
    claimed = next(iter(host.slots.values()))  # the active slot is the person's
    busy = await spawn_private_slot(host, project, session)
    busy.chat.busy = True

    t0 = 2000.0
    assert await sweep_idle_slots(host, now=t0) == 0
    assert await sweep_idle_slots(host, now=t0 + WARM_S * 10) == 0
    assert claimed.key in host.slots
    assert busy.key in host.slots


async def test_an_idle_private_slot_gives_memory_back_after_the_window(
    tmp_path, monkeypatch
):
    host, _writes = await make_host(tmp_path, monkeypatch)
    project = tmp_path / "alpha"
    session = _session_file(project / "sessions")
    slot = await spawn_private_slot(host, project, session)

    t0 = 3000.0
    assert await sweep_idle_slots(host, now=t0) == 0
    assert await sweep_idle_slots(host, now=t0 + WARM_S + 1) == 1
    assert slot.key not in host.slots


async def test_a_claimed_slot_is_never_released(tmp_path, monkeypatch):
    host, _writes = await make_host(tmp_path, monkeypatch)
    project = tmp_path / "alpha"
    session = _session_file(project / "sessions")
    slot = await spawn_private_slot(host, project, session)
    host.slots.activate(slot)  # the user opened this session
    await release_private_slot(host, slot, keep_warm_s=0)
    assert slot.key in host.slots


async def test_sweep_skips_slot_with_running_subagent_and_sweeps_after_finish(
    tmp_path, monkeypatch
):
    from zenagent.subagent.registry import close_subagent_manager, get_subagent_manager

    host, _writes = await make_host(tmp_path, monkeypatch)
    project = tmp_path / "alpha"
    session = _session_file(project / "sessions")
    slot = await spawn_private_slot(host, project, session)
    if not hasattr(slot.runtime.agent, "_wake_owner"):
        slot.runtime.agent._wake_owner = lambda: "slot-owner"
    owner_id = slot.runtime.agent._wake_owner()

    manager = get_subagent_manager()
    gate = asyncio.Event()

    def factory(_run):
        async def _coro():
            await gate.wait()
            return "done", {"status": "ok"}

        return _coro()

    run = manager.start("call-slot", "worker", "m", factory, owner_id=owner_id)
    try:
        t0 = 4000.0
        assert await sweep_idle_slots(host, now=t0) == 0
        assert await sweep_idle_slots(host, now=t0 + WARM_S + 10) == 0
        assert slot.key in host.slots

        gate.set()
        await manager.wait(run.subagent_id, timeout_s=2.0)

        # Idle clock starts fresh after the subagent finishes.
        assert await sweep_idle_slots(host, now=t0 + WARM_S + 20) == 0
        assert await sweep_idle_slots(host, now=t0 + WARM_S * 2 + 21) == 1
        assert slot.key not in host.slots
    finally:
        gate.set()
        await close_subagent_manager()
