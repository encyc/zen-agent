"""Draft editing, history recall and the submit router for typed input."""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from pathlib import Path

from zenagent.app.commands.dispatch import resolve_slash_input
from zenagent.cli.tui.widgets.prompt_input import PromptInput
from zenagent.cli.tui.widgets.transcript import TranscriptView
from zenagent.i18n import t


async def _submit_tui_input(app, text: str) -> None:
    res = await resolve_slash_input(
        text, runtime=app.runtime, commands=app.commands
    )
    if res.kind == "blocked":
        for log in app.query(TranscriptView):
            log.append_notice(res.message)
        return
    if res.kind == "prompt":
        app.history.add(text)
        await app.chat.submit(res.prompt_text)
        return
    if res.kind == "command":
        if res.is_error:
            for log in app.query(TranscriptView):
                log.append_notice(
                    t("tui.app.command_failed", name=res.command_name, error=res.message)
                )
            return
        if res.command_result is not None:
            app._handle_command_result(res.command_name, res.command_result)
        return
    if res.kind == "extension":
        app.history.add(text)
        if res.is_error:
            for log in app.query(TranscriptView):
                log.append_notice(
                    t("tui.app.command_failed", name=res.command_name, error=res.message)
                )
        elif res.message:
            for log in app.query(TranscriptView):
                log.append_notice(res.message)
        return
    if text.lstrip().startswith("/"):
        name = res.command_name or text.lstrip()[1:].partition(" ")[0]
        for log in app.query(TranscriptView):
            log.append_notice(t("tui.app.unknown_command", name=name))
        return
    app.history.add(text)
    await app.chat.submit(text)


class DraftsMixin:
    """Composer actions. History state (``self.history``) stays on the App."""

    def remove_attachment(self, index: int) -> None:
        """Click on a chip: drop that pending image."""
        self.chat.remove_attachment(index)
        self._refresh_status()

    async def on_prompt_input_submitted(self, message: PromptInput.Submitted) -> None:
        await _submit_tui_input(self, message.text)

    def action_clear_draft(self) -> None:
        """ctrl+c clears the draft (omp keeps a draft through Esc)."""
        prompt = self.query_one(PromptInput)
        if prompt.text:
            prompt.clear()

    def action_history_search(self) -> None:
        """Ctrl+R: search submitted prompts and recall one into the composer."""
        entries = self.history.entries()
        if not entries:
            self.notify(t("tui.app.no_history"), timeout=2)
            return

        from zenagent.cli.tui.screens.modals import HistorySearch

        async def selected(text: str | None) -> None:
            if not text:
                return
            prompt = self.query_one(PromptInput)
            prompt.clear()
            prompt.insert(text)
            prompt.focus()

        self.open_menu(
            "history", lambda: HistorySearch(list(reversed(entries))), selected
        )

    def action_edit_external(self) -> None:
        """ctrl+g: edit the draft in ``$VISUAL``/``$EDITOR`` and put it back."""
        prompt = self.query_one(PromptInput)
        edited = self.edit_draft_externally(prompt.text)
        if edited is None:
            return
        prompt.clear()
        prompt.insert(edited)

    def action_paste_clipboard(self) -> None:
        """ctrl+v: attach an image path from the clipboard, else paste the text.

        Terminals do not hand image bytes to the app, so the pragmatic contract
        is "copy a path, press ctrl+v": an existing image file is attached
        through the same channel as ``/image``; anything else is inserted into
        the draft as text.
        """
        from zenagent.app.clipboard import read_clipboard_text
        from zenagent.attachments import read_image_argument

        text = read_clipboard_text()
        if not text:
            self.notify(t("tui.app.clipboard_empty"), timeout=2)
            return
        candidate = text.strip()
        if candidate and "\n" not in candidate:
            path = Path(candidate).expanduser()
            if path.is_file():
                try:
                    block = read_image_argument(path)
                except ValueError:
                    block = None
                if block is not None:
                    model = self.runtime.agent.model
                    if not model.supports_vision:
                        self.notify(
                            t("cmdmsg.image_not_supported", model=model.id),
                            timeout=3,
                        )
                        return
                    self.chat.attach_image(block)
                    self.notify(
                        t("tui.app.image_attached", mime=block.mime_type), timeout=2
                    )
                    return
        self.query_one(PromptInput).insert(text)

    def edit_draft_externally(self, text: str) -> str | None:
        """Open ``text`` in the user's editor; return the result or ``None``.

        Returns ``None`` (leaving the draft untouched) when no editor is
        configured, the editor exits non-zero, or the process cannot start.
        Split out from the action so tests can drive it without a terminal.
        """
        raw = os.environ.get("VISUAL") or os.environ.get("EDITOR")
        if not raw or not raw.strip():
            self.notify(t("tui.app.no_editor"), timeout=3)
            return None
        try:
            command = shlex.split(raw)
        except ValueError:
            command = []
        if not command:
            self.notify(t("tui.app.no_editor"), timeout=3)
            return None
        with tempfile.NamedTemporaryFile(
            "w", suffix=".md", delete=False, encoding="utf-8"
        ) as handle:
            handle.write(text)
            name = handle.name
        path = Path(name)
        try:
            try:
                with self.suspend():
                    code = subprocess.call([*command, str(path)])
            except Exception as exc:  # noqa: BLE001 - never kill the app
                self.notify(t("tui.app.editor_failed", error=exc), timeout=3)
                return None
            if code != 0:
                self.notify(t("tui.app.editor_failed", error=f"exit {code}"), timeout=3)
                return None
            return path.read_text(encoding="utf-8")
        finally:
            path.unlink(missing_ok=True)

