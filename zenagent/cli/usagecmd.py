"""``zenagent usage``: tokens and spend across saved sessions via JsonlUsageLedger."""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta

from zenagent.usage import render_ledger_summary, session_paths
from zenagent.usage_ledger import JsonlUsageLedger

__all__ = ["run_usage"]

_REL_DAYS_RE = re.compile(r"^(\d+)d$", re.IGNORECASE)


def _normalize_since(since: str | None) -> tuple[str | None, int | None]:
    if not since:
        return None, None
    match = _REL_DAYS_RE.match(since.strip())
    if match:
        n = int(match.group(1))
        if n <= 0:
            raise ValueError(f"since days must be positive (got {since!r})")
        dt = datetime.now() - timedelta(days=n)
        return dt.strftime("%Y-%m-%d"), int(dt.timestamp() * 1000)
    dt = datetime.strptime(since, "%Y-%m-%d")
    return since, int(dt.timestamp() * 1000)


def run_usage(
    since: str | None = None,
    json_output: bool = False,
    print_fn=print,
    *,
    days: int | None = None,
) -> int:
    try:
        since_date, since_ms = _normalize_since(since)
        paths = session_paths(since_date)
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
