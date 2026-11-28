"""Millisecond epoch — the one clock口径 every timestamp path shares.

Session files written before this module carry whole seconds
(``int(time.time())``); new ones carry milliseconds. ``normalize_ms`` makes the
reader's job uniform: one magnitude test, no version flags, no per-callsite
branching.
"""

from __future__ import annotations

import time

__all__ = ["MILLISECOND_THRESHOLD", "normalize_ms", "now_ms"]

#: Above this a value is milliseconds; at or below it, seconds. Seconds would
#: not reach it until the year 5138, milliseconds passed it in 1973.
MILLISECOND_THRESHOLD = 10**11


def now_ms() -> int:
    """Current wall clock as integer milliseconds since the epoch."""
    return round(time.time() * 1000)


def normalize_ms(value: int | float | None) -> int | None:
    """Milliseconds for a stored timestamp, whatever precision wrote it."""
    if value is None:
        return None
    number = float(value)
    if number <= 0:
        return 0 if number == 0 else None
    return int(number) if number > MILLISECOND_THRESHOLD else int(number * 1000)
