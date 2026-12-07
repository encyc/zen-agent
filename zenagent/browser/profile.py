"""Per-project Chrome profile directory locking with temporary fallback.

One Chrome ``--user-data-dir`` cannot be shared simultaneously by two Chrome
instances. We keep a durable per-project profile under
``~/.zenagent/browser/<project_key>/profile`` (mode 0700) guarded by an
advisory lock; when another live session already holds that lock, this session
falls back to an ephemeral temporary profile deleted on release.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from zenagent.automations.file_lock import try_lock, unlock
from zenagent.project import project_key, zenagent_home

__all__ = ["ProfileLease", "acquire_profile", "browser_profile_dir"]


def browser_profile_dir(project_root: Path | str | None) -> Path:
    """Durable profile directory for ``project_root`` (or ``default``)."""
    key = project_key(project_root) if project_root else "default"
    return zenagent_home() / "browser" / key / "profile"


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)


@dataclass
class ProfileLease:
    """Active lease on either the shared project profile or a temp fallback."""

    user_data_dir: Path
    temp_profile: bool
    _lock_fd: int | None = None
    _released: bool = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        fd, self._lock_fd = self._lock_fd, None
        unlock(fd)
        if self.temp_profile:
            with contextlib.suppress(OSError):
                shutil.rmtree(self.user_data_dir, ignore_errors=True)


def acquire_profile(project_root: Path | str | None) -> ProfileLease:
    """Acquire the project's durable profile lock, else allocate a temp dir."""
    profile_dir = browser_profile_dir(project_root)
    lock_path = profile_dir.parent / "profile.lock"
    _ensure_private_dir(profile_dir.parent)
    fd: int | None = None
    with contextlib.suppress(OSError):
        fd = try_lock(lock_path)
    if fd is not None:
        _ensure_private_dir(profile_dir)
        return ProfileLease(
            user_data_dir=profile_dir,
            temp_profile=False,
            _lock_fd=fd,
        )
    temp_dir = Path(tempfile.mkdtemp(prefix="zen-browser-"))
    with contextlib.suppress(OSError):
        os.chmod(temp_dir, 0o700)
    return ProfileLease(user_data_dir=temp_dir, temp_profile=True)
