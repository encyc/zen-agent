"""Hold the machine awake while a run is going.

One assertion per process, held for the life of the latest run and released
when the last one ends (the scheduler and ``PowerWatcher`` call ``hold`` /
``release`` around runs; both are idempotent). The user's ``keep_awake``
preference (default on) gates the whole thing: a disabled preference never
takes an assertion.

The platform seam (:func:`_hold_platform` / :func:`_release_platform`) is a
module-level function pair so tests stub it without spawning processes:

* macOS: a ``caffeinate -i`` child (idle-sleep prevented; display may sleep);
* Windows: ``SetThreadExecutionState``;
* anything else: ``None`` — an unsupported platform reports ``held=False``
  rather than pretending, and releasing without a handle is a no-op.
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
from collections.abc import Callable

from zenagent import settings

__all__ = ["KeepAwake"]


def _hold_platform() -> object | None:
    """Take one platform assertion; ``None`` where unsupported or failed.

    A failure here must never break a run: losing "stay awake" costs an
    interrupted round, not data.
    """
    if sys.platform == "darwin":
        try:
            return subprocess.Popen(
                ["/usr/bin/caffeinate", "-i"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return None
    if sys.platform == "win32":  # pragma: no cover - Windows only
        import ctypes

        ES_CONTINUOUS = 0x80000000
        ES_SYSTEM_REQUIRED = 0x00000001
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(
                ES_CONTINUOUS | ES_SYSTEM_REQUIRED
            )
        except OSError:
            return None
        return True
    return None


def _release_platform(handle: object | None) -> None:
    if handle is None:
        return
    if isinstance(handle, subprocess.Popen):
        handle.terminate()
        with contextlib.suppress(OSError):
            handle.wait(timeout=5)
        return
    if handle is True and sys.platform == "win32":  # pragma: no cover - Windows only
        import ctypes

        ES_CONTINUOUS = 0x80000000
        with contextlib.suppress(OSError):
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)


class KeepAwake:
    """One idempotent power assertion, gated by the user's preference."""

    def __init__(self, enabled: Callable[[], bool] | None = None) -> None:
        if enabled is None:
            def enabled() -> bool:
                return bool(settings.get_pref("keep_awake", True))
        self.enabled = enabled
        self._handle: object | None = None

    @property
    def held(self) -> bool:
        return self._handle is not None

    def hold(self) -> None:
        """Take the assertion if not held and the preference allows it."""
        if self._handle is not None or not self.enabled():
            return
        self._handle = _hold_platform()

    def release(self) -> None:
        """Drop the assertion; harmless when nothing is held or supported."""
        handle, self._handle = self._handle, None
        _release_platform(handle)
