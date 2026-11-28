import time

from zenagent.app.clock import normalize_ms, now_ms


def test_now_ms_is_millisecond_epoch():
    # 1ms tolerance: now_ms rounds while the bounds truncate, so an exact
    # comparison is decided by where inside the millisecond we sampled.
    before = int(time.time() * 1000)
    value = now_ms()
    after = int(time.time() * 1000)
    assert before - 1 <= value <= after + 1


def test_normalize_ms_passes_through_milliseconds():
    assert normalize_ms(1_764_300_000_123) == 1_764_300_000_123


def test_normalize_ms_scales_seconds():
    assert normalize_ms(1_764_300_000) == 1_764_300_000_000


def test_normalize_ms_none_stays_none():
    assert normalize_ms(None) is None


def test_normalize_ms_zero_stays_zero():
    assert normalize_ms(0) == 0
