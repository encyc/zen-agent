"""Keep the machine awake while any slot of this host is running a round.

``caffeinate``/``SetThreadExecutionState`` asserts are per-process claims
that must be taken and released around work — not scheduled once at startup.
The scheduler holds one for the length of a round (Task 4's
:class:`~zenagent.app.power.KeepAwake`), but a *user's* long interactive run
in the foreground slot deserves the same treatment, and a laptop that sleeps
mid-run loses the round. One poller watches every slot of the host and holds
the assertion while any of them is busy, releasing when the last one goes
idle. The user's ``keep_awake`` preference gates every hold.
"""

from __future__ import annotations

import asyncio
import contextlib

from zenagent.app.power import KeepAwake

__all__ = ["PowerWatcher"]


class PowerWatcher:
    """Poll the host's slots; hold the power assertion while one is busy."""

    def __init__(
        self,
        host,
        *,
        keep_awake: KeepAwake | None = None,
        interval_s: float = 2.0,
        enabled=None,
    ) -> None:
        self._host = host
        self._interval_s = interval_s
        self._keep = keep_awake if keep_awake is not None else KeepAwake()
        self._enabled = enabled  # None → the KeepAwake's own preference check
        self._cancelled = False

    def _may_hold(self) -> bool:
        if self._enabled is not None:
            return bool(self._enabled())
        return True

    def poll(self) -> None:
        """One reconciliation: hold if any slot is busy, release otherwise."""
        if not self._may_hold():
            if self._keep.held:
                self._keep.release()
            return
        any_busy = any(slot.busy for slot in self._host._slots.values())
        if any_busy and not self._keep.held:
            self._keep.hold()
        elif not any_busy and self._keep.held:
            self._keep.release()

    async def run(self) -> None:
        """Poll forever (a cancelled task ends the watcher)."""
        while not self._cancelled:
            with contextlib.suppress(Exception):  # a poll is best-effort
                self.poll()
            await asyncio.sleep(self._interval_s)

    def cancel(self) -> None:
        """Stop the loop after its current nap."""
        self._cancelled = True
