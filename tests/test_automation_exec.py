"""One automation round in a private unattended slot."""

import sys
import time
from pathlib import Path

import pytest
from conftest import sequenced_stream

from tests.automation_helpers import make_host, real_prepare
from zenagent.app.automation.run import RunSetupError
from zenagent.app.sessions.records import session_origin
from zenagent.automations.schedule import Schedule
from zenagent.automations.store import Task, TaskStore, new_task_id
from zenagent.cli.rpc.automation_exec import (
    begin,
    request_stop,
    settle,
    warm_window,
)


def _task(project, **changes):
    fields: dict = {
        "id": new_task_id(),
        "title": "日报",
        "prompt": "跑脚本",
        "project": str(project),
        "schedule": Schedule.parse("daily 08:30"),
    }
    fields.update(changes)
    return Task(**fields)


async def _begin_a_round(tmp_path, monkeypatch, app_env, *, task=None, project=None):
    project = project or (tmp_path / "proj")
    project.mkdir(parents=True, exist_ok=True)
    host, _writes = await make_host(
        tmp_path, monkeypatch, prepare=real_prepare(sequenced_stream(["结论"]))
    )
    task = task or _task(project)
    now = time.time()
    live = await begin(host, task, trigger="schedule", missed=0, anchor=int(now), now=now)
    return host, live, task


async def test_begin_opens_a_private_slot_and_starts_the_run(tmp_path, monkeypatch, app_env):
    host, live, _task = await _begin_a_round(tmp_path, monkeypatch, app_env)
    assert live.row.status == "running"
    assert live.row.trigger == "schedule"
    assert live.slot is not None
    # The user's active slot is untouched.
    assert host.active is not live.slot
    # The run session exists and carries the automation start mark.
    session = live.slot.runtime.session.path
    assert session.exists()
    assert session_origin(session) == "automation"
    # The slot is unattended while the round runs.
    assert live.slot.runtime.ask_handler is None
    await settle(host, live, timeout_s=30, keep_warm_s=0, now=time.time)


async def test_begin_runs_store_update_off_loop(tmp_path, monkeypatch, app_env):
    import threading

    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    host, _writes = await make_host(
        tmp_path, monkeypatch, prepare=real_prepare(sequenced_stream(["结论"]))
    )
    store = TaskStore()
    task = store.add(_task(project))
    seen: list[threading.Thread] = []
    main_thread = threading.current_thread()
    real_update = store.update

    def spy_update(key, **changes):
        seen.append(threading.current_thread())
        return real_update(key, **changes)

    monkeypatch.setattr(store, "update", spy_update)
    now = time.time()
    live = await begin(
        host, task, trigger="schedule", missed=0, anchor=int(now), now=now, store=store
    )
    try:
        assert seen and all(t is not main_thread for t in seen)
    finally:
        await settle(host, live, timeout_s=30, keep_warm_s=0, now=time.time)


async def test_settle_records_done_with_a_summary_and_restores_the_slot(tmp_path, monkeypatch, app_env):
    from zenagent.cli.rpc.slot_pool import WARM_S

    host, live, _task = await _begin_a_round(tmp_path, monkeypatch, app_env)
    final = await settle(host, live, timeout_s=30, keep_warm_s=WARM_S, now=time.time)
    assert final.status == "done"
    assert final.summary == "结论"
    assert final.ended_at is not None
    assert final.duration_ms is not None
    # Parked warm: restored to an ordinary interactive slot (ask reattached,
    # confirm back on the broker) and left on a blank lazy session.
    assert live.slot.runtime.ask_handler is not None
    # Bound methods don't compare with `is`; equality is the same object+func.
    assert live.slot.broker._confirm == live.slot.server.confirm
    assert live.slot.runtime.session.path != Path(live.row.session)
    assert live.slot.key in host.slots


async def test_the_watchdog_aborts_and_records_timeout(tmp_path, monkeypatch, app_env):
    from tests.automation_helpers import hanging_stream

    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    host, _writes = await make_host(
        tmp_path, monkeypatch, prepare=real_prepare(hanging_stream())
    )
    task = _task(project)
    now = time.time()
    live = await begin(host, task, trigger="schedule", missed=0, anchor=int(now), now=now)
    final = await settle(
        host, live, timeout_s=0.05, keep_warm_s=0, now=time.time, settle_grace_s=2
    )
    assert final.status == "timeout"
    assert live.slot.chat.busy is False  # the watchdog must not wedge the controller


async def test_stop_aborts_and_records_stopped(tmp_path, monkeypatch, app_env):
    from tests.automation_helpers import hanging_stream

    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    host, _writes = await make_host(
        tmp_path, monkeypatch, prepare=real_prepare(hanging_stream())
    )
    task = _task(project)
    now = time.time()
    live = await begin(host, task, trigger="schedule", missed=0, anchor=int(now), now=now)
    request_stop(live)
    final = await settle(
        host, live, timeout_s=60, keep_warm_s=0, now=time.time, settle_grace_s=2
    )
    assert final.status == "stopped"


async def test_a_provider_error_is_failed_with_its_reason(tmp_path, monkeypatch, app_env):
    def failing_stream(model, messages, tools, options):
        from zenagent.events import AssistantEvent
        from zenagent.types import AssistantMessage, TextContent, Usage

        partial = AssistantMessage(
            content=[TextContent(text="")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        yield AssistantEvent(type="error", error="connect ECONNREFUSED")

    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    host, _writes = await make_host(
        tmp_path, monkeypatch, prepare=real_prepare(failing_stream)
    )
    task = _task(project)
    now = time.time()
    live = await begin(host, task, trigger="schedule", missed=0, anchor=int(now), now=now)
    final = await settle(host, live, timeout_s=30, keep_warm_s=0, now=time.time)
    assert final.status == "failed"
    assert final.error  # the provider's reason rides along


async def test_a_missing_project_is_a_failed_run_without_a_slot(tmp_path, monkeypatch, app_env):
    host, _writes = await make_host(
        tmp_path, monkeypatch, prepare=real_prepare(sequenced_stream(["结论"]))
    )
    task = _task(tmp_path / "never-made")
    with pytest.raises(RunSetupError) as excinfo:
        await begin(host, task, trigger="schedule", missed=0, anchor=0, now=time.time())
    assert "project directory" in excinfo.value.error
    assert len(host.slots) == 1  # no slot was spawned


@pytest.mark.skipif(sys.platform == "win32", reason="chmod")
async def test_an_unwritable_session_dir_frees_the_slot(tmp_path, monkeypatch, app_env):
    """Run sessions live under the machine-level project dir; when THAT is
    unwritable the round fails with RunSetupError and no slot is left."""
    from zenagent import project as project_module

    project = tmp_path / "locked"
    project.mkdir()
    task = _task(project)
    machine_dir = project_module.project_dir(root=project)  # ~/.zenagent/projects/<key>
    machine_dir.mkdir(parents=True, exist_ok=True)
    # app_env's sessions_dir stub ignores root; this test needs the session
    # to resolve into the (soon unwritable) machine-level project dir.
    monkeypatch.setattr(
        "zenagent.agent.session.sessions_dir",
        lambda *, root=None: project_module.project_sessions_dir(root=root)
        if root
        else tmp_path / "sessions",
    )
    host, _writes = await make_host(
        tmp_path, monkeypatch, prepare=real_prepare(sequenced_stream(["结论"]))
    )
    before = set(host.slots)
    machine_dir.chmod(0o500)
    try:
        with pytest.raises(RunSetupError):
            await begin(host, task, trigger="schedule", missed=0, anchor=0, now=time.time())
    finally:
        machine_dir.chmod(0o755)
    assert set(host.slots) == before  # nothing was spawned or left behind


async def test_a_warm_slot_is_reused_by_the_next_run(tmp_path, monkeypatch, app_env):
    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    host, _writes = await make_host(
        tmp_path, monkeypatch, prepare=real_prepare(sequenced_stream(["结论"]))
    )
    task = _task(project)
    live = await begin(host, task, trigger="manual", missed=0, anchor=0, now=time.time())
    first_session = live.slot.runtime.session.path
    await settle(host, live, timeout_s=30, keep_warm_s=900, now=time.time)
    assert live.slot.key in host.slots  # parked warm
    assert take_warm(host, project) is live.slot

    live2 = await begin(host, task, trigger="manual", missed=0, anchor=0, now=time.time())
    assert live2.slot is live.slot  # reused, no new spawn
    assert live2.slot.runtime.session.path != first_session  # on a fresh session
    await settle(host, live2, timeout_s=30, keep_warm_s=0, now=time.time)


def take_warm(host, project):
    from zenagent.cli.rpc.slot_pool import take_warm_slot

    return take_warm_slot(host, project)


async def test_begin_updates_the_task_row(tmp_path, monkeypatch, app_env):
    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    store = TaskStore(path=tmp_path / "tasks.json")
    task = _task(project)
    store.add(task)
    host, _writes = await make_host(
        tmp_path, monkeypatch, prepare=real_prepare(sequenced_stream(["结论"]))
    )
    now = time.time()
    live = await begin(
        host, task, trigger="schedule", missed=2, anchor=int(now), now=now, store=store
    )
    updated = store.load()[0]
    assert updated.run_count == 1
    assert updated.anchor_at == int(now)
    await settle(host, live, timeout_s=30, keep_warm_s=0, now=time.time)


def test_warm_window(tmp_path):
    from zenagent.cli.rpc.automation_exec import WARM_WINDOW_S as warm_s

    now = time.time()
    project = str(tmp_path / "proj")
    # Every 5 minutes: its next slot is always within the warm window. The
    # anchor is a full second ahead of `now` so the next 5-minute boundary
    # is strictly in the future (int(now) can sit inside the same minute).
    close = _task(project, schedule=Schedule.parse("every 5m"), anchor_at=int(now) + 1)
    far = _task(project, schedule=Schedule.parse("daily 23:00"), title="晚")
    assert warm_window([close, far], project, now) == warm_s
    assert warm_window([far], project, now) == 0.0
    assert warm_window([], project, now) == 0.0
    # A paused task never keeps a slot warm.
    paused = _task(
        project, schedule=Schedule.parse("every 5m"), anchor_at=int(now) + 1, status="paused"
    )
    assert warm_window([paused], project, now) == 0.0


async def test_the_run_session_is_titled_and_the_auto_titler_is_off(tmp_path, monkeypatch, app_env):
    host, live, _task = await _begin_a_round(tmp_path, monkeypatch, app_env)
    assert live.slot.runtime.auto_titler is None
    from zenagent.agent.session import session_title

    assert session_title(live.slot.runtime.session.path) == "日报 · 第 1 次"
    await settle(host, live, timeout_s=30, keep_warm_s=0, now=time.time)


async def test_an_auto_run_keeps_the_three_hard_refusals(prepared_runtime, app_env):
    """auto drops the confirm tiers but keeps catastrophic, protected reads
    and [tools] deny (spec §7.10) — pinned here so nobody 'fixes' it later."""
    from zenagent.app.permissions import PermissionBroker, PermissionGate

    gate = PermissionGate(mode="auto", deny=["evil_tool"])
    # Catastrophic deletion is still refused under auto.
    verdict = gate.assess("bash", {"command": "rm -rf /"})
    assert verdict.kind == "refuse"
    # A plain destructive command IS allowed under auto (the honest boundary).
    verdict = gate.assess("bash", {"command": "rm -rf ./build"})
    assert verdict.kind == "allow"
    # A protected credential read surfaces as confirm — and an unattended
    # broker has no one to ask, so it blocks.
    verdict = gate.assess("read_file", {"path": "~/.ssh/id_rsa"})
    assert verdict.kind == "confirm"
    broker = PermissionBroker(gate)
    broker.set_confirm(None)
    blocked = await broker.before_tool_call(
        "read_file", {"path": "~/.ssh/id_rsa"}
    )
    assert blocked is not None and blocked.get("block") is True
    # [tools] deny beats auto.
    verdict = gate.assess("evil_tool", {})
    assert verdict.kind == "refuse"


async def test_a_read_only_run_cannot_write(tmp_path, monkeypatch, app_env):
    project = tmp_path / "proj"
    project.mkdir(parents=True, exist_ok=True)
    host, _writes = await make_host(
        tmp_path, monkeypatch, prepare=real_prepare(sequenced_stream(["看过"]))
    )
    task = _task(project, permission="read-only")
    live = await begin(host, task, trigger="manual", missed=0, anchor=0, now=time.time())
    gate = live.slot.broker.gate
    assert gate.read_only is True
    allowed, _reason = await gate.check(
        "write_file", {"path": str(project / "x.txt"), "content": "x"}
    )
    assert allowed is False
    await settle(host, live, timeout_s=30, keep_warm_s=0, now=time.time)
    # After the round, the slot is back to a fresh-slot default (writable).
    assert live.slot.broker.gate.read_only is False or live.slot.key not in host.slots


async def test_settle_waits_for_inflight_subagent_before_restoring_slot(
    tmp_path, monkeypatch, app_env
):
    import asyncio

    from zenagent.subagent.registry import close_subagent_manager, get_subagent_manager

    host, live, _task = await _begin_a_round(tmp_path, monkeypatch, app_env)
    await live.idle
    owner_id = live.slot.runtime.agent._wake_owner()
    manager = get_subagent_manager()
    events: list[str] = []

    orig_reset = live.slot.reset_settings
    orig_unattended = live.slot.set_unattended

    def tracked_reset(options):
        events.append(f"reset:running={manager.has_running(owner_id)}")
        return orig_reset(options)

    def tracked_unattended(flag):
        if flag is False:
            events.append(f"unattended_off:running={manager.has_running(owner_id)}")
        return orig_unattended(flag)

    live.slot.reset_settings = tracked_reset
    live.slot.set_unattended = tracked_unattended

    gate = asyncio.Event()

    def factory(_run):
        async def _coro():
            await gate.wait()
            events.append("subagent_done")
            return "ok", {"status": "ok"}

        return _coro()

    manager.start("call-auto-1", "worker", "m", factory, owner_id=owner_id)

    async def _release_soon():
        await asyncio.sleep(0.05)
        gate.set()

    releaser = asyncio.create_task(_release_soon())
    try:
        await settle(host, live, timeout_s=5, keep_warm_s=0, now=time.time)
        assert events[0] == "subagent_done"
        assert "reset:running=False" in events
        assert "unattended_off:running=False" in events
        assert events.index("subagent_done") < events.index("reset:running=False")
        assert events.index("reset:running=False") < events.index("unattended_off:running=False")
    finally:
        await releaser
        await close_subagent_manager()


async def test_settle_cancels_inflight_subagent_on_timeout_before_restoring_slot(
    tmp_path, monkeypatch, app_env
):
    import asyncio

    from zenagent.subagent.registry import close_subagent_manager, get_subagent_manager

    host, live, _task = await _begin_a_round(tmp_path, monkeypatch, app_env)
    await live.idle
    owner_id = live.slot.runtime.agent._wake_owner()
    manager = get_subagent_manager()
    events: list[str] = []

    orig_reset = live.slot.reset_settings
    orig_unattended = live.slot.set_unattended

    def tracked_reset(options):
        events.append(f"reset:running={manager.has_running(owner_id)}")
        return orig_reset(options)

    def tracked_unattended(flag):
        if flag is False:
            events.append(f"unattended_off:running={manager.has_running(owner_id)}")
        return orig_unattended(flag)

    live.slot.reset_settings = tracked_reset
    live.slot.set_unattended = tracked_unattended

    never = asyncio.Event()

    def factory(_run):
        async def _coro():
            await never.wait()
            return "ok", {"status": "ok"}

        return _coro()

    run = manager.start("call-auto-2", "worker", "m", factory, owner_id=owner_id)
    try:
        await settle(host, live, timeout_s=0.05, keep_warm_s=0, now=time.time, settle_grace_s=0.05)
        assert run.status != "running"
        assert manager.has_running(owner_id) is False
        assert "reset:running=False" in events
        assert "unattended_off:running=False" in events
    finally:
        await close_subagent_manager()


async def test_settle_cancels_inflight_subagent_when_live_idle_raises(
    tmp_path, monkeypatch, app_env
):
    import asyncio
    from dataclasses import replace

    from zenagent.subagent.registry import close_subagent_manager, get_subagent_manager

    host, live, _task = await _begin_a_round(tmp_path, monkeypatch, app_env)
    await live.idle
    owner_id = live.slot.runtime.agent._wake_owner()
    manager = get_subagent_manager()
    events: list[str] = []

    orig_cancel_for_owner = manager.cancel_for_owner
    orig_reset = live.slot.reset_settings
    orig_unattended = live.slot.set_unattended

    async def tracked_cancel(oid, *, grace_s=5.0):
        events.append(f"cancel_for_owner:{oid}")
        return await orig_cancel_for_owner(oid, grace_s=grace_s)

    def tracked_reset(options):
        events.append(f"reset:running={manager.has_running(owner_id)}")
        return orig_reset(options)

    def tracked_unattended(flag):
        if flag is False:
            events.append(f"unattended_off:running={manager.has_running(owner_id)}")
        return orig_unattended(flag)

    manager.cancel_for_owner = tracked_cancel  # type: ignore[method-assign]
    live.slot.reset_settings = tracked_reset
    live.slot.set_unattended = tracked_unattended

    never = asyncio.Event()

    def factory(_run):
        async def _coro():
            await never.wait()
            return "ok", {"status": "ok"}

        return _coro()

    run = manager.start("call-auto-3", "worker", "m", factory, owner_id=owner_id)

    async def _boom():
        raise RuntimeError("boom in main run")

    failing_idle = asyncio.create_task(_boom())
    failing_live = replace(live, idle=failing_idle)

    try:
        with pytest.raises(RuntimeError, match="boom in main run"):
            await settle(
                host,
                failing_live,
                timeout_s=5,
                keep_warm_s=0,
                now=time.time,
                settle_grace_s=0.05,
            )
        assert f"cancel_for_owner:{owner_id}" in events
        assert run.status != "running"
        assert manager.has_running(owner_id) is False
    finally:
        await close_subagent_manager()
