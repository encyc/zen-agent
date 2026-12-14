"""Tests for zenagent.subagent.watchdog."""

from __future__ import annotations

import asyncio

from zenagent.subagent.watchdog import WIND_DOWN_PROMPT, SubagentWatchdog


async def test_idle_timeout_aborts_immediately_without_steer():
    steered: list[str] = []
    wind_downs = 0
    aborted = asyncio.Event()

    def on_wind_down() -> None:
        nonlocal wind_downs
        wind_downs += 1

    watchdog = SubagentWatchdog(
        idle_timeout_s=0.03,
        wall_timeout_s=1.0,
        wind_down_grace_s=0.05,
        on_steer=steered.append,
        on_abort=aborted.set,
        on_wind_down=on_wind_down,
    )
    watchdog.start()
    try:
        await asyncio.wait_for(aborted.wait(), timeout=1.0)
        assert steered == []
        assert wind_downs == 0
        assert watchdog.state == "aborted_idle"
        assert watchdog.winding_down is False
        assert watchdog.stop_reason == "idle_timeout"
    finally:
        await watchdog.stop()

    assert watchdog.state == "aborted_idle"
    assert watchdog.stop_reason == "idle_timeout"


async def test_activity_touches_reset_idle_timer():
    steered: list[str] = []
    aborts = 0

    def on_abort() -> None:
        nonlocal aborts
        aborts += 1

    watchdog = SubagentWatchdog(
        idle_timeout_s=0.05,
        wall_timeout_s=0.0,
        wind_down_grace_s=0.0,
        on_steer=steered.append,
        on_abort=on_abort,
    )
    watchdog.start()
    try:
        for _ in range(5):
            await asyncio.sleep(0.02)
            watchdog.touch()
        assert aborts == 0
        assert steered == []
        assert watchdog.state == "active"
        assert watchdog.stop_reason == ""
    finally:
        await watchdog.stop()

    await asyncio.sleep(0.07)
    assert aborts == 0
    assert watchdog.state == "stopped"
    assert watchdog.stop_reason == ""


async def test_wall_timeout_triggers_wind_down_steer_then_grace_abort():
    # Case 1: stopped before grace expires -> timeout_wind_down, no abort.
    steered_1: list[str] = []
    wind_down_1 = asyncio.Event()
    aborts_1 = 0

    def on_abort_1() -> None:
        nonlocal aborts_1
        aborts_1 += 1

    wd_graceful = SubagentWatchdog(
        idle_timeout_s=1.0,
        wall_timeout_s=0.03,
        wind_down_grace_s=0.2,
        on_steer=steered_1.append,
        on_abort=on_abort_1,
        on_wind_down=wind_down_1.set,
    )
    wd_graceful.start()
    try:
        await asyncio.wait_for(wind_down_1.wait(), timeout=1.0)
        assert steered_1 == [WIND_DOWN_PROMPT]
        assert wd_graceful.winding_down is True
        assert wd_graceful.state == "winding_down"
        assert aborts_1 == 0
    finally:
        await wd_graceful.stop()

    assert wd_graceful.stop_reason == "timeout_wind_down"
    assert wd_graceful.state == "stopped"
    assert wd_graceful.winding_down is False
    await asyncio.sleep(0.25)
    assert aborts_1 == 0

    # Case 2: grace expires without stop -> hard abort with stop_reason == "timeout".
    steered_2: list[str] = []
    wind_downs_2 = 0
    wind_down_2_ev = asyncio.Event()
    aborted_2 = asyncio.Event()

    def on_wind_down_2() -> None:
        nonlocal wind_downs_2
        wind_downs_2 += 1
        wind_down_2_ev.set()

    wd_hard = SubagentWatchdog(
        idle_timeout_s=1.0,
        wall_timeout_s=0.02,
        wind_down_grace_s=0.03,
        on_steer=steered_2.append,
        on_abort=aborted_2.set,
        on_wind_down=on_wind_down_2,
    )
    wd_hard.start()
    try:
        await asyncio.wait_for(wind_down_2_ev.wait(), timeout=1.0)
        await asyncio.wait_for(aborted_2.wait(), timeout=1.0)
        assert steered_2 == [WIND_DOWN_PROMPT]
        assert wind_downs_2 == 1
        assert wd_hard.state == "aborted_wall"
        assert wd_hard.winding_down is False
        assert wd_hard.stop_reason == "timeout"
    finally:
        await wd_hard.stop()

    assert wd_hard.state == "aborted_wall"
    assert wd_hard.stop_reason == "timeout"


async def test_wall_timeout_with_zero_grace_aborts_immediately():
    steered: list[str] = []
    wind_downs = 0
    aborted = asyncio.Event()

    def on_wind_down() -> None:
        nonlocal wind_downs
        wind_downs += 1

    watchdog = SubagentWatchdog(
        idle_timeout_s=1.0,
        wall_timeout_s=0.02,
        wind_down_grace_s=0.0,
        on_steer=steered.append,
        on_abort=aborted.set,
        on_wind_down=on_wind_down,
    )
    watchdog.start()
    try:
        await asyncio.wait_for(aborted.wait(), timeout=1.0)
        assert steered == []
        assert wind_downs == 0
        assert watchdog.state == "aborted_wall"
        assert watchdog.winding_down is False
        assert watchdog.stop_reason == "timeout"
    finally:
        await watchdog.stop()


async def test_both_zero_disables_watchdog():
    steered: list[str] = []
    wind_downs = 0
    aborts = 0

    def on_wind_down() -> None:
        nonlocal wind_downs
        wind_downs += 1

    def on_abort() -> None:
        nonlocal aborts
        aborts += 1

    watchdog = SubagentWatchdog(
        idle_timeout_s=0.0,
        wall_timeout_s=0.0,
        wind_down_grace_s=0.0,
        on_steer=steered.append,
        on_abort=on_abort,
        on_wind_down=on_wind_down,
    )
    watchdog.start()
    await asyncio.sleep(0.04)
    watchdog.touch()
    await asyncio.sleep(0.04)
    assert steered == []
    assert wind_downs == 0
    assert aborts == 0
    assert watchdog.state == "active"
    assert watchdog.stop_reason == ""

    await watchdog.stop()
    assert watchdog.state == "stopped"
    assert watchdog.stop_reason == ""


async def test_winding_down_ignores_idle_expiry():
    steered: list[str] = []
    wind_down_ev = asyncio.Event()
    aborted = asyncio.Event()

    watchdog = SubagentWatchdog(
        idle_timeout_s=0.03,
        wall_timeout_s=0.015,
        wind_down_grace_s=0.09,
        on_steer=steered.append,
        on_abort=aborted.set,
        on_wind_down=wind_down_ev.set,
    )
    watchdog.start()
    try:
        await asyncio.wait_for(wind_down_ev.wait(), timeout=1.0)
        # Wait past idle_timeout_s (0.03s) but before grace completes (0.09s).
        await asyncio.sleep(0.045)
        assert not aborted.is_set()
        assert watchdog.state == "winding_down"
        assert watchdog.winding_down is True

        await asyncio.wait_for(aborted.wait(), timeout=1.0)
        assert watchdog.state == "aborted_wall"
        assert watchdog.stop_reason == "timeout"
        assert steered == [WIND_DOWN_PROMPT]
    finally:
        await watchdog.stop()


async def test_stop_before_start_and_double_stop_are_safe():
    watchdog = SubagentWatchdog(
        idle_timeout_s=0.1,
        wall_timeout_s=0.1,
        wind_down_grace_s=0.05,
        on_steer=lambda _msg: None,
        on_abort=lambda: None,
    )
    await watchdog.stop()
    assert watchdog.state == "stopped"
    assert watchdog.stop_reason == ""

    await watchdog.stop()
    assert watchdog.state == "stopped"


async def test_wall_loop_suppresses_callback_exceptions_and_still_hard_aborts():
    aborted = asyncio.Event()

    def failing_steer(_msg: str) -> None:
        raise RuntimeError("steer boom")

    def failing_wind_down() -> None:
        raise RuntimeError("wind_down boom")

    watchdog = SubagentWatchdog(
        idle_timeout_s=1.0,
        wall_timeout_s=0.02,
        wind_down_grace_s=0.03,
        on_steer=failing_steer,
        on_abort=aborted.set,
        on_wind_down=failing_wind_down,
    )
    watchdog.start()
    try:
        await asyncio.wait_for(aborted.wait(), timeout=1.0)
        assert watchdog.state == "aborted_wall"
        assert watchdog.stop_reason == "timeout"
    finally:
        await watchdog.stop()
