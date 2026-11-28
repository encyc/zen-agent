"""The keep-awake assertion: held while any run is going, and only then."""

import sys

import pytest

from zenagent.app import power
from zenagent.app.power import KeepAwake


@pytest.fixture
def stub_platform(monkeypatch):
    """Replace the platform seam with call counters."""
    calls = {"hold": 0, "release": 0}
    handles: list[object] = []

    def fake_hold():
        calls["hold"] += 1
        handle = object()
        handles.append(handle)
        return handle

    def fake_release(handle):
        # `None` is the no-op path (release without a hold): not a real release.
        if handle is None:
            return
        calls["release"] += 1
        assert handle is handles[-1]

    monkeypatch.setattr(power, "_hold_platform", fake_hold)
    monkeypatch.setattr(power, "_release_platform", fake_release)
    return calls


def test_hold_and_release_are_idempotent(stub_platform):
    keep = KeepAwake(enabled=lambda: True)
    keep.hold()
    keep.hold()  # idempotent: one assertion, not two caffeinate processes
    assert keep.held is True
    assert stub_platform["hold"] == 1
    keep.release()
    keep.release()
    assert keep.held is False
    assert stub_platform["hold"] == 1
    assert stub_platform["release"] == 1


def test_a_disabled_preference_never_holds(stub_platform):
    keep = KeepAwake(enabled=lambda: False)
    keep.hold()
    assert keep.held is False
    assert stub_platform["hold"] == 0
    keep.release()
    assert stub_platform["release"] == 0


def test_release_without_hold_is_harmless(stub_platform):
    keep = KeepAwake(enabled=lambda: True)
    keep.release()
    assert stub_platform["release"] == 0


def test_an_unsupported_platform_is_a_no_op(monkeypatch):
    monkeypatch.setattr(power, "_hold_platform", lambda: None)
    released: list = []

    def fake_release(handle):
        if handle is not None:  # the real seam ignores None
            released.append(handle)

    monkeypatch.setattr(power, "_release_platform", fake_release)
    keep = KeepAwake(enabled=lambda: True)
    keep.hold()
    assert keep.held is False  # nothing to hold with: say so, don't pretend
    keep.release()
    assert released == []


def test_default_reads_the_keep_awake_preference():
    keep = KeepAwake()
    assert keep.enabled() is True  # default is on; the real pref is tested via settings


@pytest.mark.skipif(sys.platform == "win32", reason="posix paths")
def test_the_real_platform_seam_spawns_and_kills_caffeinate():
    if sys.platform != "darwin":
        assert power._hold_platform() is None
        return
    handle = power._hold_platform()
    try:
        assert handle is not None
    finally:
        power._release_platform(handle)
