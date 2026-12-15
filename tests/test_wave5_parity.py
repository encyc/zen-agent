"""Wave 5 parity tests: shared diff_preview, TUI GitReviewScreen (/review), REPL queue/subagent/diff."""

from __future__ import annotations

import asyncio
import subprocess

from conftest import text_stream

from zenagent.app.diff_preview import preview_diff
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.cli.repl_ops import (
    handle_repl_local_slash,
    make_subagent_observer,
    print_approval_diff,
)
from zenagent.cli.tui.screens.dialogs import preview_diff as dialogs_preview_diff
from zenagent.cli.tui.screens.git_review import GitReviewScreen
from zenagent.subagent.store import SubagentStore
from zenagent.types import AssistantMessage, TextContent, Usage, UserMessage


def test_shared_diff_preview_works_for_edit_and_write(tmp_path):
    target = tmp_path / "sample.py"
    target.write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")

    edit_lines = preview_diff(
        "edit_file",
        {"path": str(target), "old_string": "beta = 2", "new_string": "beta = 42"},
    )
    assert any("-beta = 2" in line for line in edit_lines)
    assert any("+beta = 42" in line for line in edit_lines)
    assert dialogs_preview_diff is preview_diff

    printed: list[str] = []
    print_approval_diff(
        "write_file",
        {"path": str(target), "content": "alpha = 99\n"},
        printed.append,
    )
    assert printed and "+alpha = 99" in printed[0]


async def test_review_command_registered_and_opens_git_review_screen(app_env, tmp_path):
    await asyncio.to_thread(
        subprocess.run, ["git", "init", "-q"], cwd=tmp_path, check=True
    )
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")

    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="ask",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        allow_missing_key=True,
    )
    try:
        assert prepared.commands is not None
        res = await prepared.commands.dispatch("review", "")
        assert res.screen == "git-review"
        screen = GitReviewScreen(tmp_path)
        assert screen.root == tmp_path
    finally:
        await prepared.runtime.close()


async def test_repl_followup_queue_and_jobs_logs(app_env, tmp_path):
    prepared = await prepare(
        RuntimeOptions(
            root=tmp_path,
            mode="ask",
            profile=AgentProfile(mcp=False, skills=False, templates=False),
        ),
        stream_fn=text_stream("ok"),
        allow_missing_key=True,
    )
    try:
        out: list[str] = []
        # /queue list on empty queue
        handled = await handle_repl_local_slash(
            "queue", "list", chat=prepared.chat, runtime=prepared.runtime, print_fn=out.append
        )
        assert handled is True
        assert any("empty" in line for line in out)

        # /followup usage when empty
        out.clear()
        handled = await handle_repl_local_slash(
            "followup", "", chat=prepared.chat, runtime=prepared.runtime, print_fn=out.append
        )
        assert handled is True
        assert any("usage" in line for line in out)

        # /jobs logs lists and prints subagent transcripts
        store = SubagentStore(prepared.runtime.session.path)
        store.begin("call-sub-1", "researcher", "test-model")
        store.append(
            "call-sub-1",
            [
                UserMessage(content="find bug", timestamp=0),
                AssistantMessage(
                    content=[TextContent(text="found root cause")],
                    provider="p",
                    model="m",
                    usage=Usage(),
                    stop_reason="stop",
                    timestamp=0,
                ),
            ],
        )
        store.finish("call-sub-1", status="ok", duration_ms=10, cost=0.0, tokens=0)

        out.clear()
        handled = await handle_repl_local_slash(
            "subagents", "logs", chat=prepared.chat, runtime=prepared.runtime, print_fn=out.append
        )
        assert handled is True
        assert any("call-sub-1" in line for line in out)

        out.clear()
        handled = await handle_repl_local_slash(
            "subagents",
            "logs call-sub-1",
            chat=prepared.chat,
            runtime=prepared.runtime,
            print_fn=out.append,
        )
        assert handled is True
        assert any("found root cause" in line for line in out)

        # Subagent observer prints concise progress lines
        out.clear()
        obs = make_subagent_observer(out.append)
        obs("call-sub-2", "start", {"name": "auditor", "model": "m1"})
        obs("call-sub-2", "end", {"status": "ok", "turns": 3})
        assert any("started auditor" in line for line in out)
        assert any("3 turn(s)" in line for line in out)
    finally:
        await prepared.runtime.close()
