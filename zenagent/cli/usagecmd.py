"""``zenagent usage``: tokens and spend across saved sessions via JsonlUsageLedger."""

from __future__ import annotations

import json
import sys
from datetime import datetime

from zenagent.usage import render_ledger_summary, session_paths
from zenagent.usage_ledger import JsonlUsageLedger

__all__ = ["run_usage"]


def _parse_since_ms(since: str | None) -> int | None:
    if not since:
        return None
    dt = datetime.strptime(since, "%Y-%m-%d")
    return int(dt.timestamp() * 1000)


def run_usage(
    since: str | None = None,
    json_output: bool = False,
    print_fn=print,
    *,
    days: int | None = None,
) -> int:
    try:
        paths = session_paths(since)
        since_ms = _parse_since_ms(since)
    except ValueError as exc:
        print(f"zenagent: bad --since value: {exc}", file=sys.stderr)
        return 1

    if days is not None and days <= 0:
        print("zenagent: --days must be a positive integer", file=sys.stderr)
        return 1

    ledger = JsonlUsageLedger()
    stats = ledger.summarize_window(days=days, since_ms=since_ms)
    sessions = len(paths)
    payload = {
        "sessions": sessions,
        "days": days,
        "total_cost": stats["total_cost"],
        "total_tokens": stats["total_tokens"],
        "models": stats["models"],
    }
    if json_output:
        print_fn(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print_fn(render_ledger_summary(stats, days=days, sessions=sessions))
    return 0
