"""Read-only background-job log overlay.

A job's output is already captured (bounded head+tail, also while running) by
``tools.jobs``; this screen is just the reader the TUI was missing.
"""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Static

from zenagent.app.views import JobLogView
from zenagent.cli.tui import palette
from zenagent.cli.tui.screens.modals import DialogScreen
from zenagent.i18n import t

__all__ = ["JobLogScreen"]

_STATUS_KEYS = {
    "running": "tui.jobs.status_running",
    "ok": "tui.jobs.status_ok",
    "failed": "tui.jobs.status_failed",
    "timed_out": "tui.jobs.status_timed_out",
}


class JobLogScreen(DialogScreen[None]):
    """``bg_1 · running · 4s`` + the command and its captured output."""

    BINDINGS = [("escape", "close", "Close")]  # noqa: RUF012 - Textual class API

    DEFAULT_CSS = """
    JobLogScreen #job-log-body {
        height: auto;
        max-height: 60vh;
    }
    JobLogScreen .job-log-text {
        height: auto;
    }
    """

    def __init__(self, view: JobLogView) -> None:
        super().__init__()
        self.view = view

    @property
    def job_id(self) -> str:
        return self.view.id

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(Text(t("tui.jobs.title")), id="dialog-title")
            yield Static(self._header(), id="dialog-body", classes="job-log-text")
            with VerticalScroll(id="job-log-body"):
                yield Static(
                    self._output(), id="job-log-output", classes="job-log-text"
                )
            yield Static(
                Text(t("tui.dialog.close")),
                id="dialog-hint",
                classes="job-log-text",
            )

    def set_view(self, view: JobLogView) -> None:
        """Swap the snapshot (the 1s poll calls this while the job runs)."""
        self.view = view
        # The poll can land between push_screen and the first compose: the
        # screen reports mounted then, but its children do not exist yet, and
        # compose() renders this view anyway. The lookup yields None in that
        # window instead of letting NoMatches escape from an event handler.
        if not self.is_mounted:
            return
        body = next(iter(self.query("#dialog-body").results(Static)), None)
        output = next(iter(self.query("#job-log-output").results(Static)), None)
        if body is None or output is None:
            return
        body.update(self._header())
        output.update(self._output())

    def _header(self) -> Text:
        status = self.view.status
        text = Text()
        text.append(self.view.id, style=palette.TEXT)
        text.append(" · ", style=palette.DIM)
        text.append(
            t(_STATUS_KEYS[status]) if status in _STATUS_KEYS else status,
            style=palette.STATE_COLORS.get(status, palette.MUTED),
        )
        if self.view.duration_ms is not None:
            text.append(f" · {self.view.duration_ms / 1000:.1f}s", style=palette.MUTED)
        if self.view.exit_code is not None:
            text.append(
                " · " + t("tui.jobs.exit", code=self.view.exit_code),
                style=palette.MUTED,
            )
        text.append("\n$ ", style=palette.DIM)
        text.append(self.view.command, style=palette.MUTED)
        return text

    def _output(self) -> Text:
        text = Text(
            self.view.output or t("tui.jobs.no_output"), style=palette.TEXT
        )
        if self.view.truncated:
            text.append(
                "\n\n" + t("tui.jobs.truncated"),
                style=palette.DIM,
            )
        return text

    def action_close(self) -> None:
        self.dismiss(None)
