"""REPL tests: input splitting, slash commands, steering while running, smoke.

A fake ``input_fn`` scripts the keystrokes and an injected ``stream_fn`` keeps
everything offline.
"""

import asyncio
import time

import pytest
from conftest import settled

import zenagent.agent.session as session_module
import zenagent.cli.repl as repl_module
from zenagent.cli.repl import repl, split_input
from zenagent.config import UserConfig
from zenagent.events import AssistantEvent
from zenagent.providers.catalog import Model
from zenagent.providers.compat import CompatFlags
from zenagent.types import (
    AssistantMessage,
    Cost,
    TextContent,
    ToolCall,
    Usage,
)


@pytest.fixture(autouse=True)
def isolate_user_config(monkeypatch):
    """Tests must not read the developer's real ~/.zenagent/config.toml."""
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config", lambda *a, **k: UserConfig()
    )


def model() -> Model:
    return Model(
        id="glm-5.3",
        provider="zai-coding-cn",
        api="openai-completions",
        base_url="https://api.test/v1",
        context_window=1000,
        max_tokens=100,
        reasoning=False,
        cost=Cost(),
        compat=CompatFlags(),
    )


def scripted_stream(delay: float = 0.0, *turns):
    class Stream:
        def __init__(self) -> None:
            self.turns = list(turns)
            self.requests: list[list] = []

        async def __call__(self, model_, messages, tools, options):
            self.requests.append(list(messages))
            text = self.turns.pop(0) if self.turns else "ok"
            partial = AssistantMessage(
                content=[],
                provider="test",
                model="m",
                usage=Usage(),
                stop_reason="pending",
                timestamp=int(time.time()),
            )
            yield AssistantEvent(type="start", partial=partial)
            if delay:
                await asyncio.sleep(delay)
            partial.content.append(TextContent(text=text))
            yield AssistantEvent(type="text_delta", partial=partial, delta=text)
            partial.stop_reason = "stop"
            yield AssistantEvent(type="done", partial=partial, reason="stop")

    return Stream()


def scripted_input(*lines: str, settle: float = 0.0):
    pending = list(lines)

    async def read() -> str:
        if settle:
            await asyncio.sleep(settle)
        if not pending:
            raise EOFError
        return pending.pop(0)

    return read


@pytest.fixture(autouse=True)
def isolated_sessions(tmp_path, monkeypatch):
    sessions_root = tmp_path / "sessions"
    monkeypatch.setattr(
        session_module, "sessions_dir", lambda *, root=None: sessions_root
    )
    return sessions_root


# ---------------------------------------------------------------------------
# input splitting
# ---------------------------------------------------------------------------


def test_split_input_prompt_and_commands():
    assert split_input("  hello world ") == ("", "hello world")
    assert split_input("/help") == ("help", "")
    assert split_input("/model deepseek-flash") == ("model", "deepseek-flash")
    assert split_input("  /THINKING   high ") == ("thinking", "high")


# ---------------------------------------------------------------------------
# slash commands
# ---------------------------------------------------------------------------


async def test_repl_smoke_two_turns_then_exit(isolated_sessions):
    stream = scripted_stream(0.0, "first answer", "second answer")
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=stream,
        input_fn=scripted_input("one", "two", "/exit", settle=0.02),
        print_fn=lambda *a, **k: None,
        api_key="k",
    mcp=False,
    )
    assert code == 0
    assert len(stream.requests) == 2
    # the session file received the four messages of both turns
    files = list(isolated_sessions.glob("*.jsonl"))
    assert len(files) == 1
    from zenagent.agent.session import Session

    assert len(Session(files[0]).load()) == 4


async def test_repl_eof_exits_cleanly(isolated_sessions):
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(0.0, "hi"),
        input_fn=scripted_input(),
        print_fn=lambda *a, **k: None,
        api_key="k",
    mcp=False,
    )
    assert code == 0


async def test_typing_while_running_steers_instead_of_stacking(isolated_sessions):
    """A line typed during a run is queued; a later request sees it as history.

    The request count is deliberately not pinned: whether the line lands at a
    step boundary or arrives after the last one (which makes ChatController
    continue the turn to deliver it, covered deterministically by
    ``test_stranded_steering_continues_the_run``) depends on when the reader
    hands it over, and a slow CI runner shifts that. The guarantees asserted
    here are the ones that must hold either way: a run never overlaps another,
    and the line is never dropped.
    """
    inner = scripted_stream(0.15, "slow answer", "second answer")
    inflight = {"now": 0}

    async def stream(model_, messages, tools, options):
        assert inflight["now"] == 0, "a run started while another was streaming"
        inflight["now"] += 1
        try:
            async for event in inner(model_, messages, tools, options):
                yield event
        finally:
            inflight["now"] -= 1

    schedule = [
        (0.0, "first"),
        (0.02, "please also check logs"),  # typed while the first run streams
        (0.30, "second"),  # typed after it settled → a real second prompt
        (1.0, "/exit"),  # after the delivery chain settles, so nothing is cut
    ]

    async def input_fn() -> str:
        delay, line = schedule.pop(0)
        if delay:
            await asyncio.sleep(delay)
        return line

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=stream,
        input_fn=input_fn,
        print_fn=lambda *a, **k: None,
        api_key="k",
    mcp=False,
    )
    assert code == 0
    assert len(inner.requests) >= 2
    request_texts = [
        m.content
        for request in inner.requests
        for m in request
        if hasattr(m, "content") and isinstance(m.content, str)
    ]
    assert "please also check logs" in request_texts


async def test_unknown_model_returns_one():
    code = await repl(
        "no-such-model",
        stream_fn=scripted_stream(),
        input_fn=scripted_input(),
        api_key="k",
        mcp=False,
    )
    assert code == 1


async def test_missing_key_starts_keyless_with_hint(monkeypatch, isolated_sessions):
    for name in ("ZAI_CODING_CN_API_KEY", "DEEPSEEK_API_KEY", "OPENCODE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    lines: list[str] = []
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(),
        input_fn=scripted_input("/exit"),
        print_fn=lambda *a, **k: lines.append("".join(str(x) for x in a)),
        mcp=False,
    )
    assert code == 0
    assert any("ZAI_CODING_CN_API_KEY" in line for line in lines), lines


# ---------------------------------------------------------------------------
# S1-T8: session commands
# ---------------------------------------------------------------------------


async def test_repl_prints_a_status_line_after_each_run(isolated_sessions):
    lines: list[str] = []
    sent: list[str] = []
    deadline = time.monotonic() + 10.0

    async def input_fn() -> str:
        if not sent:
            sent.append("hi")
            return "hi"
        # /exit aborts the run it lands on, and a slow runner can still be
        # persisting the first one -- wait for its status line instead.
        if not settled(lines):
            assert time.monotonic() < deadline, f"run never settled: {lines!r}"
            await asyncio.sleep(0.01)
            return ""
        return "/exit"

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(0.0, "hello"),
        input_fn=input_fn,
        print_fn=lambda *a, **k: lines.append("".join(str(x) for x in a)),
        api_key="k",
        mcp=False,
    )
    assert code == 0
    assert any("msgs" in line and "ctx" in line for line in lines), lines


async def test_repl_reconnects_a_late_mcp_server(tmp_path, isolated_sessions):
    import json
    import sys
    from pathlib import Path

    sentinel = tmp_path / "ready"
    flaky = Path(__file__).resolve().parent / "fixtures" / "mcp_flaky_server.py"
    mcp_file = tmp_path / "mcp.json"
    mcp_file.write_text(
        json.dumps(
            {
                "servers": {
                    "flaky": {
                        "command": [sys.executable, str(flaky)],
                        "env": {"MCP_READY_FILE": str(sentinel)},
                    }
                }
            }
        )
    )

    calls = {"n": 0}

    async def input_fn() -> str:
        await asyncio.sleep(0.02)
        calls["n"] += 1
        if calls["n"] == 1:
            return "hi"
        if calls["n"] == 2:
            sentinel.write_text("ready")  # the server comes up mid-session
            return "/mcp retry"
        return "/exit"

    lines: list[str] = []
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(0.0, "hello"),
        input_fn=input_fn,
        print_fn=lambda *a, **k: lines.append("".join(str(x) for x in a)),
        api_key="k",
        mcp_file=str(mcp_file),
        mcp_retry_interval_s=0,
    )
    assert code == 0
    joined = "\n".join(lines)
    assert "mcp: tools updated" in joined
    assert "flaky: connected" in joined


async def test_mcp_retry_typed_mid_run_waits_for_the_turn(tmp_path, isolated_sessions):
    """A live turn must not make /mcp retry hit the streaming guard.

    The REPL keeps reading while the model streams; /mcp retry rewrites the
    toolset, so it belongs with the deferred commands. This is the macOS CI
    flake: "cannot refresh tools while the agent is working".
    """
    import json
    import sys
    from pathlib import Path

    sentinel = tmp_path / "ready"
    flaky = Path(__file__).resolve().parent / "fixtures" / "mcp_flaky_server.py"
    mcp_file = tmp_path / "mcp.json"
    mcp_file.write_text(
        json.dumps(
            {
                "servers": {
                    "flaky": {
                        "command": [sys.executable, str(flaky)],
                        "env": {"MCP_READY_FILE": str(sentinel)},
                    }
                }
            }
        )
    )

    calls = {"n": 0}

    async def input_fn() -> str:
        await asyncio.sleep(0.02)
        calls["n"] += 1
        if calls["n"] == 1:
            return "hi"
        if calls["n"] == 2:
            sentinel.write_text("ready")  # the server comes up mid-run
            return "/mcp retry"
        return "/exit"

    lines: list[str] = []
    code = await repl(
        "zai-coding-cn/glm-5.3",
        # Slow enough that /mcp retry is read while the turn is still live.
        stream_fn=scripted_stream(0.3, "slow hello"),
        input_fn=input_fn,
        print_fn=lambda *a, **k: lines.append("".join(str(x) for x in a)),
        api_key="k",
        mcp_file=str(mcp_file),
        mcp_retry_interval_s=0,
    )
    assert code == 0
    joined = "\n".join(lines)
    assert "mcp: tools updated" in joined
    assert "flaky: connected" in joined


async def test_shake_typed_mid_run_waits_for_the_turn(isolated_sessions):
    """/shake rewrites the transcript; mid-run it must queue, not raise."""
    lines: list[str] = []
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(0.3, "slow hello"),
        input_fn=scripted_input("hi", "/shake images", "/exit", settle=0.02),
        print_fn=lambda *a, **k: lines.append("".join(str(x) for x in a)),
        api_key="k",
        mcp=False,
    )
    assert code == 0
    assert any("removed" in line for line in lines), lines


async def test_reload_discovers_skills_added_mid_session(tmp_path, monkeypatch):
    from zenagent.config import UserConfig

    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config", lambda *a, **k: UserConfig()
    )
    # Discovery also reads ~/.zenagent/skills: point HOME at the tmpdir so the
    # developer's own skill library cannot leak into the count below.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    lines: list[str] = []
    calls = {"n": 0}

    async def input_fn() -> str:
        await asyncio.sleep(0.02)
        calls["n"] += 1
        if calls["n"] == 1:
            return "hi"
        if calls["n"] == 2:
            skill_dir = tmp_path / ".zenagent" / "skills" / "late"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                "---\nname: late\ndescription: added mid-session\n---\nbody\n"
            )
            return "/reload"
        return "/exit"

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(0.0, "hello"),
        input_fn=input_fn,
        print_fn=lambda *a, **k: lines.append("".join(str(x) for x in a)),
        api_key="k",
        mcp=False,
    )
    assert code == 0
    joined = "\n".join(lines)
    assert "reloaded:" in joined
    assert "1 skills" in joined


async def test_a_command_typed_mid_run_acts_on_the_finished_turn(isolated_sessions):
    """/compact typed while the model streams waits, then compacts for real."""
    lines: list[str] = []
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(0.4, "slow answer", "summary of it"),
        input_fn=scripted_input("hello", "/compact", "/exit", settle=0.02),
        print_fn=lambda *a, **k: lines.append("".join(str(x) for x in a)),
        api_key="k",
        mcp=False,
    )
    assert code == 0
    # Refusing mid-run would have said "nothing to compact" and dropped it.
    assert any("compacted" in line for line in lines), lines


# ---------------------------------------------------------------------------
# S2-T10: themes and hotkeys
# ---------------------------------------------------------------------------


async def test_slash_theme_switches_and_reports(isolated_sessions):
    lines: list[str] = []

    async def input_fn() -> str:
        await asyncio.sleep(0.01)
        return "/theme mono" if len(lines) == 0 else "/exit"

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(0.0, "hi"),
        input_fn=input_fn,
        print_fn=lambda *a, **k: lines.append("".join(str(x) for x in a)),
        api_key="k",
    mcp=False,
    )
    assert code == 0
    assert any("theme -> mono" in line for line in lines)


async def test_slash_tools_lists_the_tool_set(isolated_sessions, capsys):
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(),
        api_key="k",
        input_fn=scripted_input("/tools", "/exit"),
    mcp=False,
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "tools (" in out and "read_file" in out


async def test_slash_retry_reruns_the_last_prompt(isolated_sessions, capsys):
    stream = scripted_stream(0, "first answer", "retry answer")
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=stream,
        api_key="k",
        input_fn=scripted_input("hello", "/retry", "/exit", settle=0.05),
        print_fn=lambda *a, **k: None,
    mcp=False,
    )
    assert code == 0
    assert len(stream.requests) == 2
    # retry re-sends the same prompt; the transcript never gains a second copy.
    for request in stream.requests:
        users = [m for m in request if m.to_json()["role"] == "user"]
        assert len(users) == 1 and users[0].content == "hello"


# ---------------------------------------------------------------------------
# /skill:<name> invocation (user-side body injection)
# ---------------------------------------------------------------------------


def _write_skill(root, name: str, body: str):
    directory = root / ".zenagent" / "skills" / name
    directory.mkdir(parents=True)
    path = directory / "SKILL.md"
    path.write_text(
        f"---\nname: {name}\ndescription: Build reports\n---\n{body}\n"
    )
    return path


async def test_repl_injects_the_skill_body(
    isolated_sessions, tmp_path, monkeypatch
):
    from zenagent.types import UserMessage

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_skill(tmp_path, "pdf-report", "REPL SKILL BODY")
    stream = scripted_stream(0.0, "done")
    printed: list[str] = []

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=stream,
        input_fn=scripted_input("/skill:pdf-report summarize this", "/exit", settle=0.02),
        print_fn=printed.append,
        api_key="k",
        skills=True,
        templates=False,
        mcp=False,
    )
    assert code == 0
    assert len(stream.requests) == 1
    user_messages = [
        message for message in stream.requests[0] if isinstance(message, UserMessage)
    ]
    injected = user_messages[0].content
    assert isinstance(injected, str)
    assert injected.startswith("[skill:pdf-report] summarize this")
    assert "REPL SKILL BODY" in injected
    assert "[IMPORTANT: User invoked the" in injected


async def test_repl_reports_an_unknown_skill_without_running(
    isolated_sessions, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_skill(tmp_path, "pdf-report", "body")
    stream = scripted_stream(0.0, "done")
    printed: list[str] = []

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=stream,
        input_fn=scripted_input("/skill:nope go", "/exit", settle=0.02),
        print_fn=printed.append,
        api_key="k",
        skills=True,
        templates=False,
        mcp=False,
    )
    assert code == 0
    assert stream.requests == []
    assert any("unknown skill: nope" in line for line in printed)


async def test_repl_injects_an_embedded_skill_token(
    isolated_sessions, tmp_path, monkeypatch
):
    from zenagent.types import UserMessage

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_skill(tmp_path, "pdf-report", "EMBEDDED BODY")
    stream = scripted_stream(0.0, "done")

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=stream,
        input_fn=scripted_input("please /skill:pdf-report check it", "/exit", settle=0.02),
        print_fn=lambda *a, **k: None,
        api_key="k",
        skills=True,
        templates=False,
        mcp=False,
    )
    assert code == 0
    (user_message,) = [
        message for message in stream.requests[0] if isinstance(message, UserMessage)
    ]
    injected = user_message.content
    assert isinstance(injected, str)
    assert injected.startswith("[skill:pdf-report] please check it")
    assert "EMBEDDED BODY" in injected


def test_repl_paints_tool_progress_in_place_on_a_tty(capsys):
    """A running bash call must show its latest line without spamming the log."""
    from rich.console import Console

    from zenagent.agent.loop import ToolResultAgent
    from zenagent.events import AgentEvent

    printer = repl_module._EventPrinter(
        console=Console(force_terminal=True), print_fn=lambda *args, **kwargs: None
    )
    partial = ToolResultAgent(content=[TextContent(text="building\nstep 1 of 3")])
    update = AgentEvent(
        type="tool_execution_update", tool_name="bash", partial_result=partial
    )
    printer(update)
    printer(update)  # inside the throttle window: must not repaint
    out = capsys.readouterr().out
    assert out.count("\r") == 1
    assert "⚙ bash" in out and "step 1 of 3" in out
    assert printer._progress_open is True

    printer(
        AgentEvent(
            type="tool_execution_end",
            tool_name="bash",
            result=ToolResultAgent(content=[TextContent(text="done")]),
            duration_ms=5,
        )
    )
    out = capsys.readouterr().out
    assert "\x1b[K" in out  # the progress line was cleared before the result
    assert printer._progress_open is False


def test_repl_does_not_paint_progress_without_a_terminal(capsys):
    """Pipes/redirected runs must not get carriage-return noise."""
    from zenagent.agent.loop import ToolResultAgent
    from zenagent.events import AgentEvent

    printer = repl_module._EventPrinter(console=None)
    printer(
        AgentEvent(
            type="tool_execution_update",
            tool_name="bash",
            partial_result=ToolResultAgent(content=[TextContent(text="step")]),
        )
    )
    assert capsys.readouterr().out == ""


async def test_repl_forwards_the_thinking_flag(isolated_sessions):
    seen: list = []

    async def stream(model_, messages, tools, options):
        seen.append(options.thinking)
        partial = AssistantMessage(
            content=[TextContent(text="ok")], provider="test", model="m",
            usage=Usage(), stop_reason="stop", timestamp=int(time.time()),
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=stream,
        input_fn=scripted_input("hi", "/exit"),
        print_fn=lambda *a, **k: None,
        api_key="k",
        thinking="low",
    mcp=False,
    )

    assert code == 0
    assert seen == ["low"]


async def test_repl_attaches_startup_images_to_the_first_prompt(
    isolated_sessions, tmp_path, monkeypatch
):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deep-key")
    image = tmp_path / "shot.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
    seen: list = []

    async def stream(model_, messages, tools, options):
        seen.append(messages)
        partial = AssistantMessage(
            content=[TextContent(text="ok")], provider="test", model="m",
            usage=Usage(), stop_reason="stop", timestamp=int(time.time()),
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    code = await repl(
        "deepseek/deepseek-flash",
        stream_fn=stream,
        input_fn=scripted_input("describe", "/exit"),
        print_fn=lambda *a, **k: None,
        api_key="k",
        images=[image],
    mcp=False,
    )

    assert code == 0
    kinds = [type(block).__name__ for block in seen[0][-1].content]
    assert kinds == ["ImageContent", "TextContent"]


async def test_repl_rejects_startup_images_for_a_non_vision_model(isolated_sessions, tmp_path, capsys):
    image = tmp_path / "shot.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(),
        input_fn=scripted_input(),
        print_fn=lambda *a, **k: None,
        api_key="k",
        images=[image],
    mcp=False,
    )

    assert code == 1
    assert "does not accept images" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# P1: the REPL runs on the shared Runtime
# ---------------------------------------------------------------------------


async def test_repl_exposes_the_tools_the_tui_has(
    isolated_sessions, tmp_path, monkeypatch
):
    # A project-local skill makes read_skill deterministic: a developer machine
    # with ~/.zenagent/skills must not be what makes this pass (CI has none).
    monkeypatch.chdir(tmp_path)
    skill_dir = tmp_path / ".zenagent" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: demo skill\n---\nbody\n"
    )
    seen: list[str] = []

    async def stream(model_, messages, tools, options):
        seen.extend(tool.name for tool in tools)
        partial = AssistantMessage(
            content=[TextContent(text="ok")], provider="test", model="m",
            usage=Usage(), stop_reason="stop", timestamp=int(time.time()),
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=stream,
        input_fn=scripted_input("hi", "/exit"),
        print_fn=lambda *a, **k: None,
        api_key="k",
    mcp=False,
    )

    assert code == 0
    for name in ("checkpoint", "rewind", "lsp", "todo", "subagent", "read_skill"):
        assert name in seen, name


async def test_repl_resume_loads_the_runtime_session(isolated_sessions):
    from zenagent.agent.session import Session, unique_session_path
    from zenagent.types import UserMessage

    prior = Session(unique_session_path())
    await prior.append(UserMessage(content="earlier question", timestamp=1))
    seen: list = []

    async def stream(model_, messages, tools, options):
        seen.append(messages)
        partial = AssistantMessage(
            content=[TextContent(text="ok")], provider="test", model="m",
            usage=Usage(), stop_reason="stop", timestamp=int(time.time()),
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    code = await repl(
        "zai-coding-cn/glm-5.3",
        resume=prior.path,
        stream_fn=stream,
        input_fn=scripted_input("follow-up", "/exit"),
        print_fn=lambda *a, **k: None,
        api_key="k",
    mcp=False,
    )

    assert code == 0
    texts = [
        message.content
        for message in seen[0]
        if isinstance(message, UserMessage)
    ]
    assert "earlier question" in texts


def erroring_stream(message: str = "provider exploded"):
    async def stream(model_, messages, tools, options):
        partial = AssistantMessage(
            content=[],
            provider="test",
            model="m",
            usage=Usage(),
            stop_reason="error",
            timestamp=int(time.time()),
            error_message=message,
        )
        yield AssistantEvent(type="start", partial=partial)
        yield AssistantEvent(type="error", partial=partial, reason="error")

    return stream


async def test_repl_prints_the_provider_error_after_a_failed_run(isolated_sessions):
    """A failed turn must not end with only a neutral status line."""
    printed: list[str] = []

    def print_fn(*args, **kwargs):
        printed.append(" ".join(str(arg) for arg in args))

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=erroring_stream(),
        input_fn=scripted_input("hi", "", "/exit", settle=0.2),
        print_fn=print_fn,
        api_key="k",
    mcp=False,
    )

    assert code == 0
    assert any("provider exploded" in line for line in printed)


# ---------------------------------------------------------------------------
# Single-stdin protocol: approvals and ask share the steering reader
# ---------------------------------------------------------------------------


def tool_call_stream(*calls: ToolCall, final: str = "done"):
    """A stream that issues ``calls`` on consecutive turns, then finishes."""
    pending_calls = list(calls)

    async def stream(model_, messages, tools, options):
        partial = AssistantMessage(
            content=[],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        if pending_calls:
            call = pending_calls.pop(0)
            partial.content = [call]
            yield AssistantEvent(
                type="toolcall_start", partial=partial, content_index=0, tool_call=call
            )
            yield AssistantEvent(
                type="toolcall_end", partial=partial, content_index=0, tool_call=call
            )
            partial.stop_reason = "tool_use"
            yield AssistantEvent(type="done", partial=partial, reason="tool_use")
            return
        partial.content = [TextContent(text=final)]
        partial.stop_reason = "stop"
        yield AssistantEvent(
            type="text_delta", partial=partial, content_index=0, delta=final
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


def write_call(path: str = "approved.txt", call_id: str = "c1") -> ToolCall:
    return ToolCall(
        id=call_id, name="write_file", arguments={"path": path, "content": "hello"}
    )


def wait_for_print(marker: str, printed: list[str]):
    """An awaitable clause: block until ``marker`` appeared in the output."""

    async def _wait() -> None:
        while not any(marker in line for line in printed):
            await asyncio.sleep(0.01)

    return _wait


async def _drive(tmp_path, printed, reader, stream, mode="ask"):
    """Run the REPL with stdout capture and count the LLM requests."""
    seen_requests = [0]

    async def counting_stream(*args, **kwargs):
        seen_requests[0] += 1
        async for event in stream(*args, **kwargs):
            yield event

    def print_fn(*args, **kwargs):
        printed.append(" ".join(str(arg) for arg in args))

    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=counting_stream,
        input_fn=reader,
        print_fn=print_fn,
        api_key="k",
        mode=mode,
    mcp=False,
    )
    return code, seen_requests[0]


async def test_approval_reads_through_the_injected_input_fn(
    isolated_sessions, tmp_path, monkeypatch
):
    """The approval prompt consumes the next scripted line, like ask does."""
    monkeypatch.chdir(tmp_path)
    printed: list[str] = []
    reads = [0]

    async def reader() -> str:
        reads[0] += 1
        if reads[0] == 1:
            return "hi"
        if reads[0] == 2:
            await wait_for_print("allow write_file", printed)()
            return "y"
        await wait_for_print("done", printed)()  # the run settled; no race
        return "/exit"

    code, requests = await _drive(
        tmp_path, printed, reader, tool_call_stream(write_call())
    )
    assert code == 0
    assert (tmp_path / "approved.txt").read_text() == "hello"
    # The "y" answer was consumed by the approval, not steered into a new run.
    assert requests == 2
    assert any("allow write_file" in line for line in printed)


async def test_approval_deny_keeps_the_answer_out_of_the_transcript(
    isolated_sessions, tmp_path, monkeypatch
):
    """'n' denies the write; it must not steer or start a second run."""
    monkeypatch.chdir(tmp_path)
    printed: list[str] = []
    reads = [0]

    async def reader() -> str:
        reads[0] += 1
        if reads[0] == 1:
            return "hi"
        if reads[0] == 2:
            await wait_for_print("allow write_file", printed)()
            return "n"
        await wait_for_print("done", printed)()  # the run settled; no race
        return "/exit"

    code, requests = await _drive(
        tmp_path, printed, reader, tool_call_stream(write_call())
    )
    assert code == 0
    assert not (tmp_path / "approved.txt").exists()
    assert requests == 2  # the denied call still produced its follow-up turn
    # The "n" answer never leaked into the transcript as a prompt.
    from zenagent.agent.session import Session
    from zenagent.types import UserMessage

    (session_file,) = isolated_sessions.glob("*.jsonl")
    users = [
        message
        for message in Session(session_file).load()
        if isinstance(message, UserMessage)
    ]
    assert len(users) == 1 and users[0].content == "hi"


async def test_approval_always_remembers_the_target(
    isolated_sessions, tmp_path, monkeypatch
):
    """'a' grants the exact target; the identical second call never re-asks."""
    monkeypatch.chdir(tmp_path)
    printed: list[str] = []
    reads = [0]

    async def reader() -> str:
        reads[0] += 1
        if reads[0] == 1:
            return "hi"
        if reads[0] == 2:
            await wait_for_print("allow write_file", printed)()
            return "a"
        await wait_for_print("done", printed)()  # both writes settled
        return "/exit"

    stream = tool_call_stream(
        write_call(call_id="c1"), write_call(call_id="c2"), final="done"
    )
    code, requests = await _drive(tmp_path, printed, reader, stream)
    assert code == 0
    assert requests == 3
    assert (tmp_path / "approved.txt").read_text() == "hello"
    # Exactly one approval prompt for two identical writes.
    approvals = [line for line in printed if "allow write_file" in line]
    assert len(approvals) == 1


async def test_midrun_ask_answer_is_not_stolen_by_steering(
    isolated_sessions, tmp_path, monkeypatch
):
    """The answer typed while a question is up goes to ask, not to steering."""
    monkeypatch.chdir(tmp_path)
    printed: list[str] = []
    reads = [0]

    async def reader() -> str:
        reads[0] += 1
        if reads[0] == 1:
            return "hi"
        if reads[0] == 2:
            # Only hand over the answer once the question is on screen: a
            # parked steering reader returning too early is exactly the old
            # race.
            await wait_for_print("pick one", printed)()
            return "2"
        await wait_for_print("done", printed)()  # the run settled; no race
        return "/exit"

    ask_call = ToolCall(
        id="c1",
        name="ask",
        arguments={
            "questions": [
                {
                    "id": "q1",
                    "question": "pick one",
                    "options": [{"label": "A"}, {"label": "B"}],
                }
            ]
        },
    )
    code, requests = await _drive(
        tmp_path, printed, reader, tool_call_stream(ask_call, final="done")
    )
    assert code == 0
    assert requests == 2  # the answer line did not become a steering prompt
    assert any("pick one" in line for line in printed)
    # The chosen option landed in the ask tool result, not in a second prompt.
    from zenagent.agent.session import Session

    (session_file,) = isolated_sessions.glob("*.jsonl")
    ask_results = [
        message
        for message in Session(session_file).load()
        if getattr(message, "tool_name", None) == "ask"
    ]
    assert ask_results and not ask_results[0].is_error
    assert "B" in "".join(block.text for block in ask_results[0].content)


async def test_eof_during_approval_denies_instead_of_exiting(
    isolated_sessions, tmp_path, monkeypatch
):
    """EOF while an approval owns the next line denies it and keeps running."""
    monkeypatch.chdir(tmp_path)
    printed: list[str] = []
    reads = [0]

    async def reader() -> str:
        reads[0] += 1
        if reads[0] == 1:
            return "hi"
        raise EOFError

    code, _requests = await _drive(
        tmp_path, printed, reader, tool_call_stream(write_call())
    )
    assert code == 0
    assert not (tmp_path / "approved.txt").exists()


async def test_printer_marks_a_timed_out_tool_via_the_builder():
    """The printer rides TranscriptBuilder's settle semantics: a bash call
    that timed out (bash.py: is_error stays False) shows ✗ timed out, not ✓
    (2026-11-08 followups #3 — the drift the review named)."""
    from zenagent.agent.protocol import ToolResultAgent
    from zenagent.cli.repl import _EventPrinter
    from zenagent.events import AgentEvent

    out: list[str] = []
    printer = _EventPrinter(console=None, print_fn=out.append)
    call_id = "c1"
    printer._builder.apply(
        AgentEvent(type="tool_execution_start", tool_call_id=call_id, tool_name="bash")
    )
    result = ToolResultAgent(
        content=[],
        is_error=False,
        details={"exit_code": -9, "timed_out": True},
    )
    printer(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id=call_id,
            tool_name="bash",
            result=result,
            duration_ms=90000,
        )
    )
    line = "\n".join(out)
    assert "✗" in line and "timed_out" in line, line
    assert not line.lstrip().startswith("✓"), line


async def test_repl_starts_keyless_and_prints_hint(tmp_path, monkeypatch, isolated_sessions):
    """REPL accepts keyless startup like TUI/RPC/ACP and advises /model."""
    from zenagent import settings

    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    settings.clear_cache()
    for env in (
        "ZAI_API_KEY",
        "ZAI_CODING_API_KEY",
        "ZAI_CODING_CN_API_KEY",
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(env, raising=False)

    lines: list[str] = []
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(0.0, "hi"),
        input_fn=scripted_input("/exit"),
        print_fn=lambda *a, **k: lines.append("".join(str(x) for x in a)),
        api_key=None,
        mcp=False,
    )
    assert code == 0
    assert any("/model" in line or "API" in line or "KEY" in line for line in lines), lines


async def test_repl_model_tab_completion_uses_provider_qualified_refs(
    monkeypatch, isolated_sessions
):
    """Tab completion for /model must supply provider/model-id refs."""
    captured: dict = {}

    def fake_reader(**kwargs):
        captured.update(kwargs)
        return scripted_input("/exit")

    monkeypatch.setattr("zenagent.cli.repl._make_default_reader", fake_reader)
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(0.0, "hi"),
        input_fn=None,
        print_fn=lambda *a, **k: None,
        api_key="k",
        mcp=False,
    )
    assert code == 0
    values = captured["extra_values"]["/model"]
    assert values and all("/" in ref for ref, _ in values)


async def test_repl_slash_command_exception_does_not_crash_and_desktop_is_deferred(
    monkeypatch, isolated_sessions
):
    from zenagent.app.commands.policy import DEFERRED_COMMANDS

    assert "desktop" in DEFERRED_COMMANDS

    def boom_dispatch(name, arg):
        raise RuntimeError("boom in command")

    lines: list[str] = []
    from zenagent.app.commands import registry as cmd_mod

    orig_build = cmd_mod.build_default_commands

    def patched_build(services):
        reg = orig_build(services)
        orig = reg.dispatch

        async def _dispatch(name, argument=""):
            if name == "tools":
                raise RuntimeError("boom in command")
            return await orig(name, argument)

        reg.dispatch = _dispatch
        return reg

    monkeypatch.setattr("zenagent.app.runtime.bootstrap.build_default_commands", patched_build)
    code = await repl(
        "zai-coding-cn/glm-5.3",
        stream_fn=scripted_stream(0.0, "hi"),
        input_fn=scripted_input("/tools", "/exit"),
        print_fn=lambda *a, **k: lines.append("".join(str(x) for x in a)),
        api_key="k",
        mcp=False,
    )
    assert code == 0
    assert any("boom in command" in line for line in lines), lines


def test_render_command_result_handles_secrets_target_and_display_reset():
    from types import SimpleNamespace

    from zenagent.app.commands.types import CommandResult
    from zenagent.cli.render import render_command_result

    lines: list[str] = []
    reset_called: list[bool] = []
    services = SimpleNamespace(
        runtime=SimpleNamespace(catalog={}, model=None),
        models=SimpleNamespace(current_ref=lambda: "p/m"),
        chat=SimpleNamespace(last_assistant_text=lambda: ""),
    )
    render_command_result(
        CommandResult(screen="display-reset", reset_transcript=True),
        name="fresh",
        services=services,
        print_fn=lines.append,
        keybindings=None,
        set_theme=lambda _: None,
        set_language=lambda _: None,
        on_display_reset=lambda: reset_called.append(True),
    )
    assert reset_called == [True]

