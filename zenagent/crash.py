"""Crash logs: one file per uncaught exception, never containing secrets.

A crash log is written only for an uncaught exception, and never contains
environment values or credentials — writing secrets to disk is worse than no log.
"""

from __future__ import annotations

import os
import platform
import sys
import time
import traceback
from pathlib import Path

from zenagent import __version__

__all__ = [
    "crash_log_dir",
    "install_excepthook",
    "write_crash_log",
]

_installed = False
_log_dir: Path | None = None


def crash_log_dir() -> Path:
    """Crash logs live beside the active app's other state."""
    from zenagent.project import zenagent_home

    return zenagent_home() / "logs"


def write_crash_log(
    exc_type, exc_value, exc_tb, directory: Path | None = None
) -> Path:
    """Write a crash log for one exception and return its path."""
    target_dir = Path(directory) if directory is not None else crash_log_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    path = target_dir / f"crash-{stamp}-{int(time.time() * 1000) % 1000:03d}.log"
    lines = [
        "zenagent crash report",
        f"version: {__version__}",
        f"python: {sys.version.split()[0]}",
        f"platform: {platform.platform()}",
        f"cwd: {Path.cwd()}",
        f"argv: {sys.argv}",
        "",
        "".join(traceback.format_exception(exc_type, exc_value, exc_tb)),
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    # A crash log is diagnostic, not public: ``argv`` can carry a prompt the
    # user pasted a secret into, and write_text creates it world-readable.
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


#: Marker on our hook closures, so a re-install recognises its own predecessor.
_OUR_HOOK = "_zenagent_crash_hook"

#: The excepthook chained after ours; never one of our own closures.
_previous: object = None


def _make_hook(previous):
    """Build a fresh excepthook closure chained onto ``previous``."""

    def _hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            previous(exc_type, exc_value, exc_tb)
            return
        target = _log_dir if _log_dir is not None else crash_log_dir()
        try:
            path = write_crash_log(exc_type, exc_value, exc_tb, target)
            print(f"zenagent: crash log written to {path}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - never fail while reporting a failure
            print(f"zenagent: could not write crash log: {exc}", file=sys.stderr)
        previous(exc_type, exc_value, exc_tb)

    setattr(_hook, _OUR_HOOK, True)
    return _hook


def install_excepthook(directory: Path | None = None) -> Path:
    """Install a crash-log excepthook once; returns the log directory.

    The hook is installed at startup, but the directory it writes to is
    resolved when a crash actually happens unless one is pinned here: a
    downstream app activates its own state directory later, so capturing the
    path at install time would send that app's crash log to the default
    product's ``~/.zenagent/logs``.
    """
    global _installed, _log_dir, _previous
    if _installed:
        # already installed: a pinned hook keeps its directory
        return _log_dir if _log_dir is not None else crash_log_dir()
    pinned = Path(directory) if directory is not None else None
    _log_dir = pinned
    current = sys.excepthook
    # Re-installing after a module-state reset (tests, an app re-entering
    # main) must not chain our hook onto an older copy of itself: two copies
    # write the same crash twice.
    if hasattr(current, _OUR_HOOK):
        previous = _previous if callable(_previous) else sys.__excepthook__
    else:
        previous = current
        _previous = current
    sys.excepthook = _make_hook(previous)
    _installed = True
    return pinned if pinned is not None else crash_log_dir()
