"""Opt-in RPC request log: one JSON line per handled request.

Off unless ``ZEN_RPC_LOG`` names a file. A desktop boot is a sequence of
requests over one pipe, and the only way to tell "the server took five
seconds" apart from "the server was asked five seconds late" is a timestamp
on both ends of the loop. Each line carries the request's arrival offset
(from process start), how long it took to answer, and which handler served
it — never its payload.

Best-effort by design: a log that cannot be written costs the log, never the
request.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

_TARGET = os.environ.get("ZEN_RPC_LOG", "").strip()
_PATH = Path(_TARGET).expanduser() if _TARGET else None
_STARTED = time.perf_counter()

__all__ = ["enabled", "record"]


def enabled() -> bool:
    return _PATH is not None


def record(who: str, line: str, started: float) -> None:
    """Append one request's timing. Never raises."""
    if _PATH is None:
        return
    try:
        request = json.loads(line)
        kind = request.get("type") if isinstance(request, dict) else None
        op = request.get("op") if isinstance(request, dict) else None
        request_id = request.get("id") if isinstance(request, dict) else None
    except ValueError:
        kind = op = request_id = None
    entry = {
        "at_ms": round((started - _STARTED) * 1000, 1),
        "took_ms": round((time.perf_counter() - started) * 1000, 1),
        "who": who,
        "kind": kind,
        "op": op,
        "id": request_id,
    }
    try:
        with _PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
    except OSError:
        pass

