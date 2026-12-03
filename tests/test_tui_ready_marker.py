"""The host-facing composer marker: exact bytes, real tty only, never raises."""

from __future__ import annotations

import os
import pty

from zenagent.cli.tui.ready_marker import (
    COMPOSER_READY_MARKER,
    announce_composer_ready,
    emit_composer_ready,
)


def test_marker_is_one_self_contained_osc():
    assert COMPOSER_READY_MARKER.startswith(b"\x1b]1337;")
    assert COMPOSER_READY_MARKER.endswith(b"\x07")


def test_emit_writes_the_marker_to_a_terminal():
    master, slave = pty.openpty()
    try:
        with os.fdopen(slave, "w") as stream:
            emit_composer_ready(stream)
            assert os.read(master, 128) == COMPOSER_READY_MARKER
    finally:
        os.close(master)


def test_emit_is_silent_for_a_redirected_stream(tmp_path):
    target = tmp_path / "out.txt"
    with target.open("w") as stream:
        emit_composer_ready(stream)
    assert target.read_bytes() == b""


def test_emit_ignores_a_stream_without_a_descriptor():
    class Closed:
        def fileno(self):
            raise ValueError("closed")

    emit_composer_ready(Closed())


def test_announce_prefers_the_app_driver():
    class Driver:
        def __init__(self):
            self.written = []

        def write(self, data):
            self.written.append(data)

    class App:
        _driver = Driver()

    app = App()
    announce_composer_ready(app)
    assert app._driver.written == [COMPOSER_READY_MARKER.decode("ascii")]


def test_announce_falls_back_when_the_driver_refuses():
    class Driver:
        def write(self, data):
            raise RuntimeError("driver is not in application mode")

    class App:
        _driver = Driver()

    master, slave = pty.openpty()
    try:
        with os.fdopen(slave, "w", buffering=1) as stream:
            import sys as _sys

            original = _sys.__stdout__
            _sys.__stdout__ = stream
            try:
                announce_composer_ready(App())
            finally:
                _sys.__stdout__ = original
            assert os.read(master, 128) == COMPOSER_READY_MARKER
    finally:
        os.close(master)
