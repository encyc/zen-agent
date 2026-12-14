"""Activity-based idle watchdog and two-phase wall-clock wind-down."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Literal

__all__ = [
    "WIND_DOWN_PROMPT",
    "SubagentWatchdog",
    "WatchdogState",
]

WIND_DOWN_PROMPT: str = (
    "[System time budget reached] Stop initiating new tool calls immediately. "
    "Summarize your verified findings, modified files, and any incomplete items now."
)

WatchdogState = Literal[
    "active",
    "winding_down",
    "aborted_idle",
    "aborted_wall",
    "stopped",
]


def _cancel_other_task(task: asyncio.Task[None] | None) -> None:
    current = asyncio.current_task()
    if task is not None and task is not current and not task.done():
        task.cancel()


class SubagentWatchdog:
    """Monitor child progress via an activity clock and a wall-clock wind-down."""

    def __init__(
        self,
        *,
        idle_timeout_s: float,
        wall_timeout_s: float,
        wind_down_grace_s: float,
        on_steer: Callable[[str], None],
        on_abort: Callable[[], None],
        on_wind_down: Callable[[], None] | None = None,
    ) -> None:
        self._idle_timeout_s = idle_timeout_s
        self._wall_timeout_s = wall_timeout_s
        self._wind_down_grace_s = wind_down_grace_s
        self._on_steer = on_steer
        self._on_abort = on_abort
        self._on_wind_down = on_wind_down
        self._state: WatchdogState = "active"
        self._stop_reason: str = ""
        self._last_activity: float = time.monotonic()
        self._idle_task: asyncio.Task[None] | None = None
        self._wall_task: asyncio.Task[None] | None = None

    @property
    def state(self) -> WatchdogState:
        """Current watchdog lifecycle state."""
        return self._state

    @property
    def winding_down(self) -> bool:
        """Whether the watchdog is currently in the soft wind-down grace window."""
        return self._state == "winding_down"

    @property
    def stop_reason(self) -> str:
        """Reason code set when a timeout or wind-down completed, else ``""``."""
        return self._stop_reason

    def start(self) -> None:
        """Start enabled idle and wall-clock monitor tasks on the running loop."""
        if self._state != "active":
            return
        self._last_activity = time.monotonic()
        if self._idle_timeout_s > 0 and self._idle_task is None:
            self._idle_task = asyncio.create_task(
                self._idle_loop(), name="subagent-watchdog-idle"
            )
        if self._wall_timeout_s > 0 and self._wall_task is None:
            self._wall_task = asyncio.create_task(
                self._wall_loop(), name="subagent-watchdog-wall"
            )

    def touch(self) -> None:
        """Reset the idle deadline on observed child activity."""
        self._last_activity = time.monotonic()

    async def stop(self) -> None:
        """Stop all monitor tasks and settle state if not already aborted."""
        if self._state == "winding_down":
            self._state = "stopped"
            self._stop_reason = "timeout_wind_down"
        elif self._state == "active":
            self._state = "stopped"

        tasks = (self._idle_task, self._wall_task)
        self._idle_task = None
        self._wall_task = None
        current = asyncio.current_task()
        for task in tasks:
            if task is None or task is current:
                continue
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def _trigger_abort(self, state: WatchdogState, reason: str) -> None:
        self._state = state
        self._stop_reason = reason
        _cancel_other_task(self._idle_task)
        _cancel_other_task(self._wall_task)
        self._on_abort()

    async def _sleep_until(
        self, deadline: float, expected_state: WatchdogState
    ) -> bool:
        while self._state == expected_state:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            await asyncio.sleep(remaining)
        return False

    async def _idle_loop(self) -> None:
        while self._state == "active":
            deadline = self._last_activity + self._idle_timeout_s
            remaining = deadline - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)
                continue
            self._trigger_abort("aborted_idle", "idle_timeout")
            return

    async def _wall_loop(self) -> None:
        wall_deadline = time.monotonic() + self._wall_timeout_s
        if not await self._sleep_until(wall_deadline, "active"):
            return
        if self._wind_down_grace_s <= 0:
            self._trigger_abort("aborted_wall", "timeout")
            return

        self._state = "winding_down"
        _cancel_other_task(self._idle_task)
        with contextlib.suppress(Exception):
            self._on_steer(WIND_DOWN_PROMPT)
        if self._on_wind_down is not None:
            with contextlib.suppress(Exception):
                self._on_wind_down()

        grace_deadline = time.monotonic() + self._wind_down_grace_s
        if not await self._sleep_until(grace_deadline, "winding_down"):
            return
        self._trigger_abort("aborted_wall", "timeout")
