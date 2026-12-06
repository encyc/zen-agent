"""Git Review modal: the TUI's ``/review`` panel (Phase 1C).

Reuses :mod:`zenagent.app.git_review` directly (changes, diff, stage, unstage,
discard with two-press confirmation, commit, log, show) without duplicating any
git subprocess logic.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from zenagent.app import git_review
from zenagent.cli.tui.screens.dialogs import DialogScreen
from zenagent.i18n import t

__all__ = ["GitReviewScreen"]


def _format_diff_preview(raw_diff: str, *, max_lines: int = 24) -> str:
    if not raw_diff.strip():
        return "(no diff)"
    lines = raw_diff.splitlines()
    shown = lines[:max_lines]
    if len(lines) > max_lines:
        shown.append(f"… (+{len(lines) - max_lines} more lines)")
    return "\n".join(shown)


class GitReviewScreen(DialogScreen[None]):
    """Interactive Git review panel for staging, discarding, committing, and log."""

    BINDINGS = [  # noqa: RUF012 - Textual class API
        ("escape", "close", "Close"),
        ("s", "stage_selected", "Stage"),
        ("u", "unstage_selected", "Unstage"),
        ("x", "discard_selected", "Discard"),
        ("c", "toggle_commit", "Commit"),
        ("l", "toggle_log", "Log"),
        ("r", "refresh", "Refresh"),
    ]

    def __init__(self, root: Path) -> None:
        super().__init__()
        self.root = Path(root)
        self._mode: str = "changes"  # "changes" | "log"
        self._entries: list[dict] = []
        self._commits: list[dict] = []
        self._armed_discard: str | None = None
        self._commit_open: bool = False

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(t("tui.review.title"), id="dialog-title")
            with Vertical(id="dialog-body"):
                yield Static("", id="review-status")
                yield OptionList(id="review-list")
                yield Static("", id="review-preview")
                commit_input = Input(
                    placeholder=t("tui.review.commit_placeholder"),
                    id="review-commit-input",
                )
                commit_input.display = False
                yield commit_input
            yield Static(t("tui.review.hint"), id="dialog-hint")

    def on_mount(self) -> None:
        self.run_worker(self._load_changes())

    def _set_status(self, text: str) -> None:
        self.query_one("#review-status", Static).update(text)

    def _set_preview(self, text: str) -> None:
        self.query_one("#review-preview", Static).update(text)

    async def _load_changes(self) -> None:
        self._mode = "changes"
        self._armed_discard = None
        data = await asyncio.to_thread(git_review.changes, self.root)
        option_list = self.query_one("#review-list", OptionList)
        option_list.clear_options()
        self._entries = []
        if not data.get("is_repo"):
            self._set_status(t("tui.review.not_repo", root=self.root))
            self._set_preview("")
            return
        branch = data.get("branch") or "HEAD"
        staged = data.get("staged", [])
        unstaged = data.get("unstaged", [])
        untracked = data.get("untracked", [])
        self._set_status(
            f"{branch} · staged={len(staged)} · unstaged={len(unstaged)} · untracked={len(untracked)}"
        )
        for group, badge, staged_flag in (
            (staged, "S", True),
            (unstaged, "M", False),
            (untracked, "?", False),
        ):
            for item in group:
                path = item.get("path") if isinstance(item, dict) else str(item)
                if not path:
                    continue
                idx = len(self._entries)
                self._entries.append(
                    {"path": path, "staged": staged_flag, "untracked": badge == "?"}
                )
                option_list.add_option(Option(f"[{badge}] {path}", id=f"chg-{idx}"))
        if not self._entries:
            option_list.add_option(Option(t("tui.review.clean"), disabled=True))
            self._set_preview("")
        else:
            option_list.highlighted = 0
            await self._load_selected_diff(0)

    async def _load_log(self) -> None:
        self._mode = "log"
        self._armed_discard = None
        data = await asyncio.to_thread(git_review.log, self.root, limit=25)
        option_list = self.query_one("#review-list", OptionList)
        option_list.clear_options()
        self._commits = list(data.get("commits", []))
        self._set_status(f"git log ({len(self._commits)} commits)")
        if not self._commits:
            option_list.add_option(Option("(no commits)", disabled=True))
            self._set_preview("")
            return
        for idx, commit in enumerate(self._commits):
            sha = str(commit.get("sha", ""))[:7]
            subject = str(commit.get("subject", ""))
            option_list.add_option(Option(f"{sha}  {subject}", id=f"log-{idx}"))
        option_list.highlighted = 0
        await self._load_selected_commit(0)

    async def _load_selected_diff(self, index: int) -> None:
        if index < 0 or index >= len(self._entries):
            self._set_preview("")
            return
        entry = self._entries[index]
        data = await asyncio.to_thread(
            git_review.diff, self.root, entry["path"], staged=bool(entry["staged"])
        )
        self._set_preview(_format_diff_preview(str(data.get("diff", ""))))

    async def _load_selected_commit(self, index: int) -> None:
        if index < 0 or index >= len(self._commits):
            self._set_preview("")
            return
        sha = str(self._commits[index].get("sha", ""))
        if not sha:
            return
        data = await asyncio.to_thread(git_review.show, self.root, sha)
        self._set_preview(_format_diff_preview(str(data.get("diff", ""))))

    def _current_entry(self) -> dict | None:
        if self._mode != "changes":
            return None
        option_list = self.query_one("#review-list", OptionList)
        idx = option_list.highlighted
        if idx is None or idx < 0 or idx >= len(self._entries):
            return None
        return self._entries[idx]

    @on(OptionList.OptionHighlighted, "#review-list")
    def _on_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._armed_discard = None
        if self._mode == "changes":
            self.run_worker(self._load_selected_diff(event.option_index))
        else:
            self.run_worker(self._load_selected_commit(event.option_index))

    def action_refresh(self) -> None:
        if self._mode == "changes":
            self.run_worker(self._load_changes())
        else:
            self.run_worker(self._load_log())

    def action_toggle_log(self) -> None:
        if self._mode == "changes":
            self.run_worker(self._load_log())
        else:
            self.run_worker(self._load_changes())

    def action_stage_selected(self) -> None:
        entry = self._current_entry()
        if entry is None:
            return
        self.run_worker(self._run_write(git_review.stage, entry["path"]))

    def action_unstage_selected(self) -> None:
        entry = self._current_entry()
        if entry is None:
            return
        self.run_worker(self._run_write(git_review.unstage, entry["path"]))

    def action_discard_selected(self) -> None:
        entry = self._current_entry()
        if entry is None:
            return
        path = entry["path"]
        if self._armed_discard != path:
            self._armed_discard = path
            self._set_status(t("tui.review.confirm_discard", path=path))
            return
        self._armed_discard = None
        self.run_worker(self._run_write(git_review.discard, path))

    def action_toggle_commit(self) -> None:
        inp = self.query_one("#review-commit-input", Input)
        self._commit_open = not self._commit_open
        inp.display = self._commit_open
        if self._commit_open:
            inp.value = ""
            inp.focus()
        else:
            self.query_one("#review-list", OptionList).focus()

    @on(Input.Submitted, "#review-commit-input")
    def _on_commit_submitted(self, event: Input.Submitted) -> None:
        message = event.value.strip()
        inp = self.query_one("#review-commit-input", Input)
        inp.display = False
        self._commit_open = False
        if not message:
            return
        self.run_worker(self._run_commit(message))

    async def _run_write(self, fn, path: str) -> None:
        try:
            await asyncio.to_thread(fn, self.root, [path])
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"git error: {exc}")
            return
        await self._load_changes()

    async def _run_commit(self, message: str) -> None:
        try:
            res = await asyncio.to_thread(git_review.commit, self.root, message)
        except Exception as exc:  # noqa: BLE001
            self._set_status(f"commit failed: {exc}")
            return
        sha = str(res.get("sha", ""))[:7]
        self._set_status(f"committed {sha}")
        await self._load_changes()
