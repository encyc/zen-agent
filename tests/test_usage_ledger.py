import json
from datetime import date, datetime
from pathlib import Path

import pytest

from zenagent.types import AssistantMessage, Usage
from zenagent.usage_hook import UsageRecord
from zenagent.usage_ledger import JsonlUsageLedger


def _ts(y, m, d, h=12):
    return int(datetime(y, m, d, h, 0, 0).timestamp() * 1000)

def _rec(ts_ms, model="glm-5.3-flash", inp=100, out=50, cr=20, cw=10, source="agent", session_id="s1"):
    return UsageRecord(
        timestamp_ms=ts_ms, provider="zai", model=model,
        input=inp, output=out, cache_read=cr, cache_write=cw, reasoning=None,
        cost_input=0.0, cost_output=0.0, cost_cache_read=0.0, cost_cache_write=0.0, cost_total=0.0,
        stop_reason="stop", session_id=session_id, source=source, tags={},
    )

def test_backfill_respects_earliest_live_cutoff_and_is_idempotent(tmp_path: Path):
    ledger_dir = tmp_path / "usage"
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    sess = sessions_dir / "20261201-100000.jsonl"
    old_msg = AssistantMessage(content=[], provider="zai", model="m1", usage=Usage(input=100, output=20), stop_reason="stop", timestamp=_ts(2026, 12, 1))
    live_msg = AssistantMessage(content=[], provider="zai", model="m1", usage=Usage(input=300, output=40), stop_reason="stop", timestamp=_ts(2026, 12, 5))
    sess.write_text("\n".join([json.dumps(old_msg.to_json()), json.dumps(live_msg.to_json())]) + "\n", encoding="utf-8")

    ledger = JsonlUsageLedger(ledger_dir)
    # 模拟升级后先实时写入 12 月 5 日的对话，之后才首次打开 Usage 页
    ledger.record(_rec(_ts(2026, 12, 5), model="m1", inp=300, out=40, cr=0, cw=0))

    imported1 = ledger.backfill_if_needed([sess])
    imported2 = ledger.backfill_if_needed([sess])
    assert imported1 == 1
    assert imported2 == 0
    stats = ledger.summarize(days=30, today=date(2026, 12, 8))
    assert stats["overview"]["total_tokens"] == 120 + 340

def test_streaks_peak_and_corrupt_line_tolerance(tmp_path: Path):
    ledger = JsonlUsageLedger(tmp_path / "usage")
    for d, inp in [(1, 100), (2, 200), (3, 500), (6, 50), (7, 60)]:
        ledger.record(_rec(_ts(2026, 12, d), inp=inp, out=0, cr=0, cw=0))
    # 注入损坏行
    (tmp_path / "usage" / "2026-12.jsonl").open("a", encoding="utf-8").write("{broken json\n")

    stats = ledger.summarize(days=30, today=date(2026, 12, 8))
    assert stats["overview"]["peak_day_tokens"] == 500
    assert stats["overview"]["peak_day_date"] == "2026-12-03"
    assert stats["overview"]["longest_streak_days"] == 3
    assert stats["overview"]["current_streak_days"] == 0  # 12月8日为0 -> 严格连续为0

    ledger.record(_rec(_ts(2026, 12, 8), inp=10, out=0, cr=0, cw=0))
    stats2 = ledger.summarize(days=30, today=date(2026, 12, 8))
    assert stats2["overview"]["current_streak_days"] == 3  # 6, 7, 8 三天连续

def test_empty_ledger_returns_zero_overview(tmp_path: Path):
    ledger = JsonlUsageLedger(tmp_path / "empty_usage")
    stats = ledger.summarize(days=7, today=date(2026, 12, 8))
    assert stats["overview"] == {
        "total_tokens": 0,
        "peak_day_tokens": 0,
        "peak_day_date": None,
        "current_streak_days": 0,
        "longest_streak_days": 0,
    }
    assert stats["daily_by_model"] == []
    assert stats["models"] == []

def test_concurrent_first_backfill_imports_once(tmp_path: Path):
    """Two concurrent first-time backfills (e.g. two usage_stats RPC calls
    racing) must import the history exactly once — a double import is
    permanent and silent once the marker lands."""
    import threading

    ledger_dir = tmp_path / "usage"
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    sess = sessions_dir / "20261201-100000.jsonl"
    old_msg = AssistantMessage(content=[], provider="zai", model="m1", usage=Usage(input=100, output=20), stop_reason="stop", timestamp=_ts(2026, 12, 1))
    sess.write_text(json.dumps(old_msg.to_json()) + "\n", encoding="utf-8")

    ledger = JsonlUsageLedger(ledger_dir)
    barrier = threading.Barrier(2)
    results: list[int] = []

    def run() -> None:
        barrier.wait()
        results.append(ledger.backfill_if_needed([sess]))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(results) == 1
    stats = ledger.summarize(days=30, today=date(2026, 12, 8))
    assert stats["overview"]["total_tokens"] == 120

def test_non_object_json_lines_are_tolerated(tmp_path: Path):
    """A valid-JSON line that is not an object (torn concurrent append,
    external corruption) must degrade to a skipped row, never crash the
    reader — and never take the host RPC loop down."""
    ledger = JsonlUsageLedger(tmp_path / "usage")
    ledger.record(_rec(_ts(2026, 12, 3), inp=500, out=0, cr=0, cw=0))
    with (tmp_path / "usage" / "2026-12.jsonl").open("a", encoding="utf-8") as f:
        f.write("42\n[1,2,3]\n\"a string\"\n")

    stats = ledger.summarize(days=30, today=date(2026, 12, 8))
    assert stats["overview"]["peak_day_tokens"] == 500
    with pytest.raises(ValueError):
        UsageRecord.from_json(42)  # type: ignore[arg-type]

def test_zero_timestamp_record_does_not_disable_backfill(tmp_path: Path):
    ledger_dir = tmp_path / "usage"
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    sess = sessions_dir / "20261201-100000.jsonl"
    old_msg = AssistantMessage(content=[], provider="zai", model="m1", usage=Usage(input=100, output=20), stop_reason="stop", timestamp=_ts(2026, 12, 1))
    sess.write_text(json.dumps(old_msg.to_json()) + "\n", encoding="utf-8")

    ledger = JsonlUsageLedger(ledger_dir)
    ledger.record(_rec(0, inp=10, out=0, cr=0, cw=0))  # corrupt torn row
    assert ledger.backfill_if_needed([sess]) == 1
