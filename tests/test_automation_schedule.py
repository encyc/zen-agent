import time
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from zenagent.automations.schedule import Schedule


def _local(y, mo, d, h, mi):  # 本地时间 → epoch
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


def test_interval_minutes_align_to_the_clock_edge():
    s = Schedule.parse("every 7m")
    assert s.next_slot(_local(2026, 11, 28, 9, 56)) == _local(2026, 11, 28, 10, 0)
    assert s.next_slot(_local(2026, 11, 28, 9, 0)) == _local(2026, 11, 28, 9, 7)


def test_interval_hours_restart_each_day():
    assert Schedule.parse("every 5h@30").next_slot(
        _local(2026, 11, 28, 20, 30)
    ) == _local(2026, 11, 29, 0, 30)


def test_daily_weekly_monthly():
    assert Schedule.parse("daily 08:30").next_slot(
        _local(2026, 11, 28, 8, 30)
    ) == _local(2026, 11, 29, 8, 30)
    # 2026-11-27 是周五
    assert Schedule.parse("weekly mon-fri@09:00").next_slot(
        _local(2026, 11, 27, 10, 0)
    ) == _local(2026, 11, 30, 9, 0)
    assert Schedule.parse("monthly last@10:00").next_slot(
        _local(2026, 2, 1, 0, 0)
    ) == _local(2026, 2, 28, 10, 0)


def test_daily_schedule_uses_explicit_timezone():
    after = datetime(2025, 12, 31, 16, 0, tzinfo=UTC).timestamp()
    slot = Schedule.parse("daily 09:30").next_slot(after, tz="Asia/Shanghai")
    assert slot is not None
    assert datetime.fromtimestamp(slot, tz=UTC) == datetime(
        2026, 1, 1, 1, 30, tzinfo=UTC
    )


def test_explicit_timezone_skips_a_dst_gap():
    after = datetime(2026, 3, 8, 5, 0, tzinfo=UTC).timestamp()  # 00:00 EST
    slot = Schedule.parse("daily 02:30").next_slot(after, tz="America/New_York")
    assert slot is not None
    local = datetime.fromtimestamp(slot, tz=UTC).astimezone(
        ZoneInfo("America/New_York")
    )
    assert (local.month, local.day, local.hour, local.minute) == (3, 9, 2, 30)


def test_once_is_strictly_after_and_none_once_passed():
    at = _local(2026, 12, 1, 9, 0)
    assert Schedule.parse("once 2026-12-01 09:00").next_slot(at - 1) == at
    assert Schedule.parse("once 2026-12-01 09:00").next_slot(at) is None


def test_cron_lists_ranges_steps_and_sunday():
    assert Schedule.parse("cron 0 9 * * 1-5").next_slot(
        _local(2026, 11, 27, 10, 0)
    ) == _local(2026, 11, 30, 9, 0)
    assert Schedule.parse("*/15 */2 * * *").next_slot(
        _local(2026, 11, 28, 9, 16)
    ) == _local(2026, 11, 28, 10, 0)
    # 7 也是周日；2026-11-30 是周一
    assert Schedule.parse("0 0 * * 7").next_slot(_local(2026, 11, 30, 1, 0)) == _local(
        2026, 12, 6, 0, 0
    )


def test_slots_between_counts_and_caps():
    s = Schedule.parse("daily 08:30")
    # (start, end] — start at the caught-up slot itself, which is how
    # automation_due counts `missed` (the rounds beyond the one being run).
    assert s.slots_between(_local(2026, 11, 26, 8, 30), _local(2026, 11, 28, 9, 0)) == 2
    assert Schedule.parse("every 1m").slots_between(0, 1e12) == 999


@pytest.mark.parametrize(
    "raw",
    [
        "every 5m",
        "daily 09:00",
        "weekly mon,wed@09:00",
        "monthly 1@10:00",
        "once 2026-12-01 09:00",
        "cron 0 9 * * *",
    ],
)
def test_json_round_trip(raw):
    s = Schedule.parse(raw)
    assert Schedule.from_json(s.to_json()) == s


@pytest.mark.parametrize(
    "bad",
    [
        "every 0m",
        "daily 25:00",
        "weekly @09:00",
        "monthly 32@10:00",
        "once 2026-13-01 09:00",
        "cron 0 9 * *",
        "tomorrow",
    ],
)
def test_rejections(bad):
    with pytest.raises(ValueError):
        Schedule.parse(bad)


def test_the_month_length_is_the_calendar_even_in_dst_zones(monkeypatch):
    """Review I1: a clock-diff month length floors the spring month (31d − 1h)
    to 30 and the walk skips its last day."""
    from zenagent.automations.schedule import _last_day_of, _next_day

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        assert _last_day_of(2026, 3) == 31
        # Walking day by day from March 30 must land on March 31, not April.
        assert _next_day(2026, 3, 30) == (2026, 3, 31)
        assert _next_day(2026, 3, 31) == (2026, 4, 1)
        year, month, day = 2026, 3, 30
        for _expected in range(2):
            year, month, day = _next_day(year, month, day)
        assert (year, month, day) == (2026, 4, 1)
    finally:
        monkeypatch.undo()
        time.tzset()


def test_a_local_time_inside_a_dst_gap_never_raises(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        first = Schedule.parse("daily 02:30").next_slot(_local(2027, 3, 13, 12, 0))
        assert first is not None and first > _local(2027, 3, 13, 12, 0)
        assert Schedule.parse("daily 02:30").next_slot(first) == _local(
            2027, 3, 15, 2, 30
        )
    finally:
        monkeypatch.undo()
        time.tzset()
