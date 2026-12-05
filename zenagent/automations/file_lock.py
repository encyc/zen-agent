"""Advisory cross-process file locks: try, wait, and release.

Three shapes, one file:

* :func:`try_lock` — take it or lose now (``None`` means someone else holds it);
* :func:`exclusive_lock` — a context manager that waits up to ``wait_s``;
* :func:`unlock` — release a descriptor, tolerating ``None``.

Used by the automations store (writers of ``tasks.json``) and the scheduler
(``scheduler.lock``, one scheduler per user). Semantics mirror
``app/session_lease``'s lock: an OS that cannot lock at all raises ``OSError``
rather than pretending the lock was taken — a lock that silently does nothing
is worse than none.
"""

from __future__ import annotations

import contextlib
import errno
import os
import time
from collections.abc import Generator
from pathlib import Path

__all__ = ["exclusive_lock", "try_lock", "unlock"]

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

try:  # Windows
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore[assignment]

_LOCK_BUSY_ERRNOS = (
    errno.EACCES,
    errno.EAGAIN,
    errno.EWOULDBLOCK,
    errno.ENOLCK,
    errno.EDEADLK,
    getattr(errno, "EDEADLOCK", errno.EDEADLK),
)

_RETRY_INTERVAL_S = 0.05


def _lock_fd(fd: int) -> None:
    """Lock ``fd`` exclusively and non-blockingly, or raise ``BlockingIOError``."""
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in _LOCK_BUSY_ERRNOS:
                raise BlockingIOError("lock is held") from exc
            raise
        return
    if msvcrt is not None:  # pragma: no cover - Windows only
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if exc.errno in _LOCK_BUSY_ERRNOS or winerror == 33:
                raise BlockingIOError("lock is held") from exc
            raise
        return
    raise OSError("this platform offers no file locking")  # pragma: no cover


def try_lock(path: Path) -> int | None:
    """Open and exclusively lock ``path``; ``None`` when someone else holds it.

    An OS that cannot lock raises ``OSError`` — callers must not mistake
    "cannot lock here" for "nobody holds it".
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        _lock_fd(fd)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


def unlock(fd: int | None) -> None:
    """Release and close a descriptor from :func:`try_lock`; ``None`` is a no-op."""
    if fd is None:
        return
    with contextlib.suppress(OSError):
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
        elif msvcrt is not None:  # pragma: no cover - Windows only
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    with contextlib.suppress(OSError):
        os.close(fd)


@contextlib.contextmanager
def exclusive_lock(path: Path, *, wait_s: float = 5.0) -> Generator[int | None]:
    """Hold ``path``'s lock for the block, waiting up to ``wait_s`` first.

    Yields the descriptor. Waited out: raises ``BlockingIOError``. A
    filesystem without locking raises ``OSError`` — the caller decides what
    "cannot lock" means; nothing here degrades to pretending.
    """
    deadline = time.monotonic() + wait_s
    fd = try_lock(path)
    while fd is None:
        if time.monotonic() >= deadline:
            raise BlockingIOError(f"lock is still held after {wait_s}s: {path}")
        time.sleep(_RETRY_INTERVAL_S)
        fd = try_lock(path)
    try:
        yield fd
    finally:
        unlock(fd)
