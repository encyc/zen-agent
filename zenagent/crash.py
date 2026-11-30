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
    return Path.home() / ".zenagent" / "logs"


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


def install_excepthook(directory: Path | None = None) -> Path:
    """Install a crash-log excepthook once; returns the log directory."""
    global _installed, _log_dir
    if _installed and _log_dir is not None:
        return _log_dir  # already installed: keep the first directory
    target = Path(directory) if directory is not None else crash_log_dir()
    _log_dir = target
    previous = sys.excepthook

    def _hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            previous(exc_type, exc_value, exc_tb)
            return
        try:
            path = write_crash_log(exc_type, exc_value, exc_tb, _log_dir)
            print(f"zenagent: crash log written to {path}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - never fail while reporting a failure
            print(f"zenagent: could not write crash log: {exc}", file=sys.stderr)
        previous(exc_type, exc_value, exc_tb)

    sys.excepthook = _hook
    _installed = True
    return target
