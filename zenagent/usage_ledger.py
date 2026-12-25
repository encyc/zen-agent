"""Local monthly-sharded JSONL ledger for LLM usage records.

One ``UsageRecord`` per line under ``~/.zenagent/usage/YYYY-MM.jsonl``
(overridable via ``ZENAGENT_USAGE_DIR``). The Zen Agent app mounts a process
wide default ledger as a usage sink at runtime assembly; downstream SDK
embeddings decide their own sink wiring and never get one for free.

First query triggers a one-shot backfill of historical session ``.jsonl``
files (marked by ``.backfill.json``). The cutoff is the earliest live
non-backfill record already in the ledger, so upgrading after days of real
conversation never double-counts: history is only imported below that edge.
Everything here is best-effort — a torn line, a bad directory or a failed
write degrades to a warning, never an error in the main conversation.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from zenagent.clock import now_ms
from zenagent.types import AssistantMessage, message_from_json
from zenagent.usage_hook import UsageRecord, register_usage_sink

__all__ = [
    "JsonlUsageLedger",
    "default_usage_dir",
    "ensure_default_ledger_registered",
]

logger = logging.getLogger(__name__)

#: Source label for records imported from historical session files.
BACKFILL_SOURCE = "session_backfill"

_MARKER_NAME = ".backfill.json"

#: Full heatmap window: 53 week columns of 7 days.
_ACTIVITY_DAYS = 53 * 7


def default_usage_dir() -> Path:
    """Machine-wide usage ledger directory; tests monkeypatch ``zenagent_home``."""
    env = os.environ.get("ZENAGENT_USAGE_DIR")
    if env:
        return Path(env)
    from zenagent import project

    return project.zenagent_home() / "usage"


def _month_of(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000).strftime("%Y-%m")


def _date_of(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000).strftime("%Y-%m-%d")


class JsonlUsageLedger:
    """Append-only monthly JSONL shards plus tolerant aggregation."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = (
            Path(directory) if directory is not None else default_usage_dir()
        )
        self._lock = threading.Lock()

    # -- write side ---------------------------------------------------------

    def _month_file(self, month: str) -> Path:
        return self.directory / f"{month}.jsonl"

    def record(self, r: UsageRecord) -> None:
        """Append one record to its month shard; IO failures are warnings."""
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            line = json.dumps(r.to_json(), ensure_ascii=False, separators=(",", ":"))
            with self._lock, self._month_file(_month_of(r.timestamp_ms)).open(
                "a", encoding="utf-8"
            ) as f:
                f.write(line + "\n")
        except OSError:
            logger.warning("usage ledger write failed", exc_info=True)

    # -- read side ----------------------------------------------------------

    def _read_records(self) -> list[UsageRecord]:
        records: list[UsageRecord] = []
        try:
            files = sorted(self.directory.glob("*.jsonl"))
        except OSError:
            return records
        for path in files:
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(UsageRecord.from_json(json.loads(line)))
                except (ValueError, TypeError):
                    continue  # tolerate torn or corrupted lines
        return records

    def _marker_path(self) -> Path:
        return self.directory / _MARKER_NAME

    def _live_cutoff_ms(self) -> int:
        """Earliest live record already written after upgrade; `now` if none.

        A corrupt record with ``timestamp_ms=0`` must not pin the cutoff to
        zero — that would make every historical message fail the import test
        while the marker still gets written, silently disabling backfill
        forever."""
        live = [
            r.timestamp_ms
            for r in self._read_records()
            if r.source != BACKFILL_SOURCE and r.timestamp_ms > 0
        ]
        return min(live) if live else now_ms()

    def backfill_if_needed(self, session_files: list[Path] | None = None) -> int:
        """One-shot import of historical session usage; idempotent via marker.

        Only messages strictly older than the live cutoff are imported, so a
        ledger that has been recording real conversations never double-counts
        the days since the upgrade. The whole check-import-mark sequence is
        serialized process-wide: two concurrent first-time queries (e.g. two
        ``usage_stats`` RPC calls racing) would otherwise both scan and both
        import, and the marker then bakes the doubling in forever.
        """
        if self._marker_path().exists():
            return 0
        with _backfill_lock:
            return self._backfill_locked(session_files)

    def _backfill_locked(self, session_files: list[Path] | None) -> int:
        if self._marker_path().exists():
            return 0
        cutoff_ms = self._live_cutoff_ms()
        if session_files is None:
            from zenagent.usage import session_paths

            session_files = session_paths()
        imported = 0
        for path in session_files:
            try:
                lines = Path(path).read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    message = message_from_json(json.loads(line))
                except (ValueError, TypeError):
                    continue  # tolerate torn or legacy lines
                if not isinstance(message, AssistantMessage):
                    continue
                if message.timestamp >= cutoff_ms:
                    continue  # live records already cover from the cutoff on
                usage = message.usage
                if (
                    usage.input
                    + usage.output
                    + usage.cache_read
                    + usage.cache_write
                    == 0
                ):
                    continue  # zero-token rows are noise, never counted
                self.record(
                    UsageRecord(
                        timestamp_ms=message.timestamp,
                        provider=message.provider,
                        model=message.model,
                        input=usage.input,
                        output=usage.output,
                        cache_read=usage.cache_read,
                        cache_write=usage.cache_write,
                        reasoning=usage.reasoning,
                        cost_input=usage.cost.input,
                        cost_output=usage.cost.output,
                        cost_cache_read=usage.cost.cache_read,
                        cost_cache_write=usage.cost.cache_write,
                        cost_total=usage.cost.total,
                        stop_reason=str(message.stop_reason),
                        session_id=None,
                        source=BACKFILL_SOURCE,
                        tags={},
                    )
                )
                imported += 1
        try:
            self._marker_path().write_text(
                json.dumps(
                    {
                        "version": 1,
                        "completed_at_ms": now_ms(),
                        "cutoff_ms": cutoff_ms,
                        "imported": imported,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError:
            logger.warning("usage backfill marker write failed", exc_info=True)
        return imported

    # -- aggregation --------------------------------------------------------

    def summarize(self, *, days: int = 30, today: date | None = None) -> dict:
        """Aggregate the whole ledger for the Usage page."""
        today = today or date.today()
        records = self._read_records()

        per_day: dict[str, dict[str, int]] = {}
        per_day_model: dict[tuple[str, str], dict] = {}
        per_model: dict[str, dict] = {}
        total_tokens = 0
        for r in records:
            day = _date_of(r.timestamp_ms)
            tokens = r.total_tokens
            bucket = per_day.setdefault(day, {"tokens": 0, "calls": 0})
            bucket["tokens"] += tokens
            bucket["calls"] += 1
            total_tokens += tokens
            model = r.model or "unknown"
            row = per_day_model.setdefault(
                (day, model),
                {
                    "date": day,
                    "model": model,
                    "input": 0,
                    "output": 0,
                    "cache_read": 0,
                    "cache_write": 0,
                    "total": 0,
                    "calls": 0,
                },
            )
            row["input"] += r.input
            row["output"] += r.output
            row["cache_read"] += r.cache_read
            row["cache_write"] += r.cache_write
            row["total"] += tokens
            row["calls"] += 1
            mrow = per_model.setdefault(
                model,
                {
                    "model": model,
                    "calls": 0,
                    "input": 0,
                    "output": 0,
                    "cache_read": 0,
                    "cache_write": 0,
                    "total": 0,
                },
            )
            mrow["calls"] += 1
            mrow["input"] += r.input
            mrow["output"] += r.output
            mrow["cache_read"] += r.cache_read
            mrow["cache_write"] += r.cache_write
            mrow["total"] += tokens

        peak_day_tokens = 0
        peak_day_date: str | None = None
        for day in sorted(per_day):
            if per_day[day]["tokens"] > peak_day_tokens:
                peak_day_tokens = per_day[day]["tokens"]
                peak_day_date = day

        active_days = sorted(d for d, v in per_day.items() if v["tokens"] > 0)
        longest = 0
        run = 0
        prev: date | None = None
        for day_str in active_days:
            day_date = date.fromisoformat(day_str)
            run = (
                run + 1
                if prev is not None and day_date == prev + timedelta(days=1)
                else 1
            )
            longest = max(longest, run)
            prev = day_date
        current = 0
        if today.isoformat() in active_days:
            probe = today
            while probe.isoformat() in active_days:
                current += 1
                probe -= timedelta(days=1)

        # Heatmap window: the 53 full weeks (Sun→Sat) containing `today`;
        # cells after today stay in the sequence as future zeros.
        end = today + timedelta(days=(6 - today.weekday()) % 7)
        start = end - timedelta(days=_ACTIVITY_DAYS - 1)
        daily_activity = []
        for i in range(_ACTIVITY_DAYS):
            day = (start + timedelta(days=i)).isoformat()
            entry = per_day.get(day)
            daily_activity.append(
                {
                    "date": day,
                    "tokens": entry["tokens"] if entry else 0,
                    "calls": entry["calls"] if entry else 0,
                }
            )

        window_start = (today - timedelta(days=days - 1)).isoformat()
        daily_by_model = sorted(
            (
                row
                for row in per_day_model.values()
                if row["date"] >= window_start and row["total"] > 0
            ),
            key=lambda row: (row["date"], row["model"]),
        )
        models = sorted(per_model.values(), key=lambda row: -row["total"])

        return {
            "overview": {
                "total_tokens": total_tokens,
                "peak_day_tokens": peak_day_tokens,
                "peak_day_date": peak_day_date,
                "current_streak_days": current,
                "longest_streak_days": longest,
            },
            "daily_activity": daily_activity,
            "daily_by_model": daily_by_model,
            "models": models,
        }

    def summarize_window(
        self, *, days: int | None = None, since_ms: int | None = None
    ) -> dict:
        """Aggregate ledger records within ``days`` or since ``since_ms``, including cost."""
        if days is not None and days <= 0:
            raise ValueError("days must be a positive integer")
        self.backfill_if_needed()
        cutoff_ms: int | None = since_ms
        if days is not None:
            days_cutoff = now_ms() - days * 86_400_000
            cutoff_ms = (
                max(cutoff_ms, days_cutoff) if cutoff_ms is not None else days_cutoff
            )

        records = self._read_records()
        calls = 0
        inp = 0
        out = 0
        cache_r = 0
        cache_w = 0
        total_tokens = 0
        total_cost = 0.0
        models: dict[str, dict] = {}
        for r in records:
            if cutoff_ms is not None and r.timestamp_ms < cutoff_ms:
                continue
            calls += 1
            inp += r.input
            out += r.output
            cache_r += r.cache_read
            cache_w += r.cache_write
            total_tokens += r.total_tokens
            total_cost += r.cost_total
            model = r.model or "unknown"
            entry = models.setdefault(
                model,
                {
                    "provider": r.provider,
                    "calls": 0,
                    "input": 0,
                    "output": 0,
                    "cache_read": 0,
                    "cache_write": 0,
                    "cost": 0.0,
                },
            )
            entry["calls"] += 1
            entry["input"] += r.input
            entry["output"] += r.output
            entry["cache_read"] += r.cache_read
            entry["cache_write"] += r.cache_write
            entry["cost"] += r.cost_total

        return {
            "days": days,
            "calls": calls,
            "input": inp,
            "output": out,
            "cache_read": cache_r,
            "cache_write": cache_w,
            "total_tokens": total_tokens,
            "total_cost": total_cost,
            "models": models,
        }


_default_ledger: JsonlUsageLedger | None = None
_default_lock = threading.Lock()

#: Shared across instances: the RPC handler builds a fresh ledger per
#: request, so a per-instance lock would not serialize concurrent backfills.
_backfill_lock = threading.Lock()


def ensure_default_ledger_registered(
    directory: Path | None = None,
) -> JsonlUsageLedger:
    """Mount the process-wide ledger as a usage sink exactly once."""
    global _default_ledger
    with _default_lock:
        if _default_ledger is None:
            ledger = JsonlUsageLedger(directory)
            register_usage_sink(ledger.record)
            _default_ledger = ledger
        return _default_ledger
