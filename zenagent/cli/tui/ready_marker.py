"""The composer-ready marker a host harness watches for.

A host that drives the TUI over a pty (Orca, or any ACP-less supervisor) has one
question between prompts: *will the composer take a paste right now?* Output
silence cannot answer it — the Textual composer repaints on a cursor blink, so
the render never goes quiet. This module writes one byte-exact signal instead,
as an OSC the terminal swallows, at the moments the prompt is mounted, focused
and idle.
"""

from __future__ import annotations

import os
import sys

__all__ = ["COMPOSER_READY_MARKER", "announce_composer_ready", "emit_composer_ready"]

#: OSC 1337 payload with a private tag: terminals ignore unknown OSC bodies, so
#: the marker only ever exists in the pty byte stream the host scans.
COMPOSER_READY_MARKER = b"\x1b]1337;zen-composer-ready\x07"


def _terminal_fd(stream) -> int | None:
    """The descriptor behind ``stream``; Textual rebinds ``sys.stdout``, so fall
    back to the process's own stdout, which is the pty the host is reading."""
    candidates = [stream, sys.__stdout__, getattr(sys, "stdout", None)]
    for candidate in candidates:
        try:
            fd = candidate.fileno()
        except (AttributeError, OSError, ValueError):
            continue
        try:
            if os.isatty(fd):
                return fd
        except OSError:
            continue
    return None


def announce_composer_ready(app) -> None:
    """Announce readiness through the app's own driver.

    A raw ``os.write`` on stdout can land in the middle of a frame's escape
    sequence and corrupt it, so the marker goes through the driver that owns the
    terminal; the descriptor path stays as the fallback for drivers that refuse.
    """
    # Textual 8 exposes the driver as `_driver`; keep the public name for other releases.
    driver = getattr(app, "driver", None) or getattr(app, "_driver", None)
    write = getattr(driver, "write", None)
    if callable(write):
        try:
            write(COMPOSER_READY_MARKER.decode("ascii"))
            return
        except (AssertionError, OSError, RuntimeError, ValueError):
            pass
    emit_composer_ready()


def emit_composer_ready(stream=None) -> None:
    """Write the marker to the terminal, or do nothing when there is none.

    Never raises into the UI: a host that cannot see the marker degrades to its
    own timeout, which is better than dropping the composer over a closed pty.
    """
    fd = _terminal_fd(stream if stream is not None else sys.__stdout__)
    if fd is None:
        return
    try:
        os.write(fd, COMPOSER_READY_MARKER)
    except OSError:
        return
