"""Re-export cross-process file locks from ``zenagent.automations.file_lock``."""

from __future__ import annotations

from zenagent.automations.file_lock import exclusive_lock, try_lock, unlock

__all__ = ["exclusive_lock", "try_lock", "unlock"]
