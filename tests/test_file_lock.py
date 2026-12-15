import pytest

from zenagent.automations.file_lock import exclusive_lock, try_lock, unlock


def test_try_lock_is_exclusive_and_unlock_releases(tmp_path):
    path = tmp_path / "x.lock"
    fd = try_lock(path)
    assert fd is not None
    assert try_lock(path) is None  # held by us: a second taker gets nothing
    unlock(fd)
    again = try_lock(path)
    assert again is not None
    unlock(again)


def test_unlock_without_a_lock_is_harmless():
    unlock(None)


def test_exclusive_lock_times_out(tmp_path):
    path = tmp_path / "y.lock"
    fd = try_lock(path)
    assert fd is not None
    try:
        with pytest.raises(BlockingIOError), exclusive_lock(path, wait_s=0.1):
            pass
    finally:
        unlock(fd)


def test_exclusive_lock_acquires_and_releases(tmp_path):
    path = tmp_path / "z.lock"
    with exclusive_lock(path, wait_s=0.1) as fd:
        assert fd is not None
        assert try_lock(path) is None  # still held inside the block
    assert try_lock(path) is not None  # released on exit
