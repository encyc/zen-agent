"""Shared fixtures for app-layer and TUI tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from zenagent.config import UserConfig

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_guard(repo_root: Path):
    """Allow a MemoryStore write only when its library is not the real repo's."""
    resolved = repo_root.resolve()

    def guard(store, method: str) -> None:
        memory_dir = Path(store.memory_dir)
        try:
            memory_dir.resolve().relative_to(resolved)
        except ValueError:
            return None
        raise AssertionError(
            f"{method} would write the real project memory at {memory_dir}; "
            "point the store at tmp_path"
        )

    return guard


@pytest.fixture(autouse=True)
def no_real_project_memory_writes(monkeypatch):
    """A test run must never touch the developer's own ``.zenagent/memory/``."""
    from zenagent.agent.memory_store import MemoryStore

    guard = _write_guard(_REPO_ROOT)
    for method in ("write_entry", "update_entry", "delete_entry", "journal"):
        original = getattr(MemoryStore, method)

        def wrapped(self, *args, _original=original, _method=method, **kwargs):
            guard(self, _method)
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(MemoryStore, method, wrapped)


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    """Isolated HOME-ish environment: known key, default config, temp sessions."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.delenv("ZAI_CODING_CN_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config", lambda *args, **kwargs: UserConfig(default_model="deepseek/deepseek-flash")
    )
    monkeypatch.setattr(
        "zenagent.agent.session.sessions_dir",
        lambda *, root=None: tmp_path / "sessions",
    )
    return tmp_path


@pytest.fixture(autouse=True)
def isolated_project_home(tmp_path, monkeypatch):
    """Never read or write the developer's real ~/.zenagent/projects."""
    from zenagent import project

    monkeypatch.setattr(project, "zenagent_home", lambda: tmp_path / "zenagent-home")


@pytest.fixture(autouse=True)
def isolated_mcp_boot_config(monkeypatch):
    """A runtime boot in a test must not spawn the developer's own MCP servers.

    ``mcp.config.config_path`` is ``Path.home()``-relative rather than
    project-home relative, so a bootstrap used to read the person's real
    ``~/.zenagent/mcp.json``: every such test spawned their ``npx`` and
    ``ssh`` servers and paged the network — slow, flaky offline, and not what
    the test is about. Only the *boot* is redirected: the config-path
    semantics (layering, the project trust gate) stay available to tests that
    assert on them, and an explicit ``--mcp-file`` still reads that file.
    """
    from zenagent.app.runtime import plugin_wiring
    from zenagent.mcp.config import load_mcp_config as real

    def boot_config(path=None, *, cwd=None):
        return real(path, cwd=cwd) if path is not None else {}

    monkeypatch.setattr(plugin_wiring, "load_mcp_config", boot_config)


@pytest.fixture(autouse=True)
async def close_automation_test_hosts():
    """Close hosts the automation helpers built, once the test is over.

    A real bootstrap acquires the process-wide job manager for its runtime;
    only ``Runtime.close`` gives the reference back. A test that leaves its
    host open leaks the reference into :mod:`zenagent.tools.jobs` globals and
    the next refcount test in the suite inherits a phantom holder.
    """
    from tests.automation_helpers import _CREATED_HOSTS

    yield
    while _CREATED_HOSTS:
        host = _CREATED_HOSTS.pop()
        for slot in list(host.slots.values()):
            await slot.close()


@pytest.fixture(autouse=True)
def restore_process_cwd():
    """A test that drives the CLI in-process must not move the suite's cwd.

    ``zenagent.cli.main`` chdirs on ``--cwd`` on purpose (the process is about
    to exit), so a test calling it leaves every later test — and every project
    root resolved from the cwd — inside that test's tmp directory.
    """
    import os

    original = os.getcwd()
    yield
    if os.getcwd() != original:
        os.chdir(original)


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    """Never read or write the developer's real ~/.zenagent/settings.json."""
    from zenagent import settings

    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    monkeypatch.setattr(settings, "config_path", lambda: tmp_path / "no-config.toml")
    settings.clear_cache()
    yield
    settings.clear_cache()


@pytest.fixture(autouse=True)
def isolated_user_config(tmp_path, monkeypatch):
    """Never read the developer's real ~/.zenagent/config.toml."""
    from pathlib import Path

    from zenagent import config

    real_home = Path.home()
    real_config_path = config.config_path

    def safe_config_path() -> Path:
        resolved = real_config_path()
        if resolved == real_home / ".zenagent" / "config.toml":
            return tmp_path / "no-user-config.toml"
        return resolved

    monkeypatch.setattr(config, "config_path", safe_config_path)


@pytest.fixture(autouse=True)
def isolated_tui_history(tmp_path, monkeypatch):
    """Never write the developer's real ~/.zenagent/tui-history.jsonl."""
    from zenagent.cli.tui import history as history_module

    monkeypatch.setattr(
        history_module, "default_history_path", lambda: tmp_path / "tui-history.jsonl"
    )


@pytest.fixture(autouse=True)
def isolated_plugins_root(tmp_path, monkeypatch):
    """Never discover or install into the developer's real ~/.zenagent/plugins."""
    from zenagent.plugins import discovery

    monkeypatch.setattr(discovery, "installed_root", lambda: tmp_path / "plugins")


@pytest.fixture(autouse=True)
def isolated_update_check(tmp_path, monkeypatch):
    """Update checks never run or touch the real cache file in tests."""
    monkeypatch.setenv("ZENAGENT_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("ZENAGENT_UPDATE_CACHE_PATH", str(tmp_path / "update.json"))


_GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "ZenAgent Tests",
    "GIT_AUTHOR_EMAIL": "tests@zenagent.invalid",
    "GIT_COMMITTER_NAME": "ZenAgent Tests",
    "GIT_COMMITTER_EMAIL": "tests@zenagent.invalid",
}


@pytest.fixture(autouse=True)
def isolated_git_identity(monkeypatch):
    """``git commit`` in a test repo never depends on the machine's identity.

    A bare CI runner has no ``user.name``/``user.email`` and a dotless hostname,
    so git cannot even auto-detect an author and the commit dies with exit 128
    ("Author identity unknown") — which is how the worktree-heavy tests went red
    on ubuntu while the identical code stayed green on macOS. The env vars win
    over any config file, so every runner commits the same way.
    """
    for name, value in _GIT_IDENTITY.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
async def runtime_factory(app_env):
    """Build Runtime instances for tests; closes them all on teardown.

    The legacy role kwargs (``mcp``/``skills``/``tools_allow``…) are folded
    into an ``AgentProfile`` here, so tests exercise the same assembly seam the
    production callers use without repeating the profile construction.
    """
    from dataclasses import replace

    from zenagent.app.runtime.agent_profile import AgentProfile
    from zenagent.app.runtime.core import Runtime, RuntimeOptions

    created = []
    profile_keys = {
        "mcp",
        "skills",
        "templates",
        "plugins",
        "context_files",
        "project_sessions",
        "tools_allow",
        "extra_tools",
        "extra_prompt",
    }

    async def make(*, stream_fn=None, **overrides):
        profile = overrides.pop(
            "profile", AgentProfile(mcp=False, skills=False, templates=False)
        )
        changes = {
            key: overrides.pop(key)
            for key in list(overrides)
            if key in profile_keys
        }
        if changes.get("tools_allow") is not None:
            changes["tools_allow"] = tuple(changes["tools_allow"])
        if changes.get("extra_tools") is not None:
            changes["extra_tools"] = tuple(changes["extra_tools"])
        if changes:
            profile = replace(profile, **changes)
        options = RuntimeOptions(profile=profile, **overrides)
        runtime = await Runtime.bootstrap(options, stream_fn=stream_fn)
        created.append(runtime)
        return runtime

    yield make
    for runtime in created:
        await runtime.close()


@pytest.fixture
async def runtime_without_glm_key(runtime_factory):
    """A runtime whose zai provider has no API key configured."""
    return await runtime_factory()


def text_stream(text: str = "ok"):
    """A fake StreamFn that answers with fixed text."""

    async def stream(model, messages, tools, options):
        from zenagent.events import AssistantEvent
        from zenagent.types import AssistantMessage, TextContent, Usage

        partial = AssistantMessage(
            content=[TextContent(text=text)],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


@pytest.fixture
async def session_runtime(runtime_factory, app_env):
    """Runtime whose sessions live in the temp dir and whose runs are offline."""
    return await runtime_factory(stream_fn=text_stream())


@pytest.fixture
async def services(session_runtime):
    """The container build_default_commands expects."""
    from zenagent.app.chat import ChatController
    from zenagent.app.commands.registry import AppServices
    from zenagent.app.models import ModelManager
    from zenagent.app.sessions.manager import SessionManager

    runtime = session_runtime
    return AppServices(
        runtime=runtime,
        chat=ChatController(runtime),
        models=ModelManager(runtime),
        sessions=SessionManager(runtime),
    )


@pytest.fixture
async def fake_runtime(runtime_factory):
    """Runtime with an offline stream, for TUI pilot tests."""
    return await runtime_factory(stream_fn=text_stream())


def scripted_stream(*turns):
    """A StreamFn replaying one explicit script per request.

    Each turn is a sequence of ``("tool", (id, name, arguments))``,
    ``("text", text)`` and ``("end", reason)`` steps. ``requests`` keeps the
    messages every call received, so a test can assert what the model saw —
    including the system prefix the loop adds.
    """
    from zenagent.events import AssistantEvent
    from zenagent.types import AssistantMessage, TextContent, ToolCall, Usage

    class Stream:
        def __init__(self) -> None:
            self.turns = [list(turn) for turn in turns]
            self.requests: list[list] = []

        async def __call__(self, model, messages, tools, options):
            assert self.turns, "unexpected extra stream call"
            self.requests.append(list(messages))
            partial = AssistantMessage(
                content=[], provider="p", model="m", usage=Usage(),
                stop_reason="pending", timestamp=0,
            )
            yield AssistantEvent(type="start", partial=partial)
            for kind, payload in self.turns.pop(0):
                if kind == "text":
                    partial.content.append(TextContent(text=payload))
                    yield AssistantEvent(
                        type="text_delta", partial=partial,
                        content_index=0, delta=payload,
                    )
                elif kind == "tool":
                    call_id, name, arguments = payload
                    call = ToolCall(id=call_id, name=name, arguments=arguments)
                    partial.content.append(call)
                    yield AssistantEvent(
                        type="toolcall_end", partial=partial,
                        content_index=0, tool_call=call,
                    )
                elif kind == "end":
                    partial.stop_reason = payload
                    yield AssistantEvent(
                        type="done", partial=partial, reason=payload
                    )

    return Stream()


def tool_then_text_stream():
    """First turn asks for read_file, second answers — exercises tool cards."""
    from zenagent.events import AssistantEvent
    from zenagent.types import (
        AssistantMessage,
        TextContent,
        ToolCall,
        ToolResultMessage,
        Usage,
    )

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[], provider="p", model="m", usage=Usage(),
            stop_reason="pending", timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        last = messages[-1]
        if isinstance(last, ToolResultMessage):
            partial.content = [TextContent(text="all done")]
            partial.stop_reason = "stop"
            yield AssistantEvent(
                type="text_delta", partial=partial, content_index=0, delta="all done"
            )
            yield AssistantEvent(type="done", partial=partial, reason="stop")
            return
        call = ToolCall(id="c1", name="read_file", arguments={"path": "README.md"})
        partial.content = [call]
        yield AssistantEvent(
            type="toolcall_start", partial=partial, content_index=0, tool_call=call
        )
        yield AssistantEvent(
            type="toolcall_end", partial=partial, content_index=0, tool_call=call
        )
        partial.stop_reason = "tool_use"
        yield AssistantEvent(type="done", partial=partial, reason="tool_use")

    return stream


@pytest.fixture
async def chat_app_with_one_tool(runtime_factory):
    from zenagent.cli.tui.app import ZenAgentApp

    runtime = await runtime_factory(stream_fn=tool_then_text_stream())
    return ZenAgentApp(runtime)


@pytest.fixture
async def gated_app(runtime_factory):
    """App with a stream that stays running until the returned gate is set."""
    import asyncio

    from zenagent.cli.tui.app import ZenAgentApp
    from zenagent.events import AssistantEvent
    from zenagent.types import AssistantMessage, TextContent, Usage

    gate = asyncio.Event()

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="")], provider="p", model="m",
            usage=Usage(), stop_reason="pending", timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        await gate.wait()
        partial.content[0].text = "done"
        partial.stop_reason = "stop"
        yield AssistantEvent(type="text_delta", partial=partial, content_index=0, delta="done")
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    return ZenAgentApp(runtime), gate


@pytest.fixture
async def picker_app(fake_runtime):
    from zenagent.cli.tui.app import ZenAgentApp

    return ZenAgentApp(fake_runtime)


@pytest.fixture
async def narrow_app(fake_runtime):
    from zenagent.cli.tui.app import ZenAgentApp

    return ZenAgentApp(fake_runtime)


@pytest.fixture
async def polish_app(fake_runtime):
    from zenagent.cli.tui.app import ZenAgentApp

    return ZenAgentApp(fake_runtime)


def sequenced_stream(texts: list[str]):
    """One fixed answer per call, in order."""
    remaining = list(texts)

    async def stream(model, messages, tools, options):
        from zenagent.events import AssistantEvent
        from zenagent.types import AssistantMessage, TextContent, Usage

        text = remaining.pop(0) if remaining else "done"
        partial = AssistantMessage(
            content=[TextContent(text=text)], provider="p", model="m",
            usage=Usage(), stop_reason="pending", timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


def settled(lines: list[str]) -> bool:
    """True once the classic REPL printed its status line, i.e. no run is live.

    The REPL keeps reading while a run streams, so a scripted reader that types
    a slash command right after a prompt races the end of the turn -- and
    ``/compact`` and ``/reload`` refuse mid-run by design. Returning ``""`` is
    the REPL's documented no-op (it ``continue``s): the loop then reaps, and
    this predicate says when the run really settled, so no command is lost.
    """
    return any("msgs" in line and "ctx" in line for line in lines)


@pytest.fixture(autouse=True)
def _reset_i18n_locale():
    """Keep the global locale deterministic across tests."""
    from zenagent import i18n

    i18n.set_locale("en")
    yield
    i18n.set_locale("en")


@pytest.fixture
def prepared_runtime(runtime_factory):
    """A Runtime + ChatController pair for the automation runner tests.

    ``hang=True`` replaces the stream with one that never finishes, so a round's
    watchdog is what ends it. The runtime is closed by ``runtime_factory``'s
    teardown; the hanging stream is cancelled with the run task.
    """
    import asyncio

    from zenagent.app.chat import ChatController

    async def make(*, hang: bool = False, fail: bool = False, root=None):
        if fail:

            async def stream(model, messages, tools, options):
                from zenagent.events import AssistantEvent
                from zenagent.types import AssistantMessage, TextContent, Usage

                partial = AssistantMessage(
                    content=[TextContent(text="")],
                    provider="p",
                    model="m",
                    usage=Usage(),
                    stop_reason="error",
                    timestamp=0,
                    error_message="provider exploded",
                )
                yield AssistantEvent(type="start", partial=partial)
                yield AssistantEvent(type="done", partial=partial, reason="error")

            return await runtime_factory(stream_fn=stream, root=root)
        if hang:

            async def stream(model, messages, tools, options):
                """A stream that only ends when the abort token fires.

                A real provider watches ``options.abort`` and raises ``Aborted``;
                a fake that merely sleeps would make ``chat.abort()`` look
                broken, so this one polls the same token the transport uses.
                """
                from zenagent.events import Aborted, AssistantEvent
                from zenagent.types import AssistantMessage, TextContent, Usage

                partial = AssistantMessage(
                    content=[TextContent(text="working")],
                    provider="p",
                    model="m",
                    usage=Usage(),
                    stop_reason="pending",
                    timestamp=0,
                )
                yield AssistantEvent(type="start", partial=partial)
                token = options.abort
                for _ in range(3600):
                    if token is not None and token.aborted:
                        raise Aborted("aborted by the test fake stream")
                    await asyncio.sleep(0.01)
                raise AssertionError("the run was never aborted")

            stream_fn = stream
        else:
            stream_fn = text_stream()
        return await runtime_factory(stream_fn=stream_fn, root=root)

    async def build(*, hang: bool = False, fail: bool = False, root=None):
        runtime = await make(hang=hang, fail=fail, root=root)
        # The automation daemon relies on the project run ledger, which the app
        # assembly attaches — `Runtime.bootstrap` alone does not.
        from zenagent.app.runtime.run_wiring import attach_run_recorder

        attach_run_recorder(runtime)
        return runtime, ChatController(runtime)

    return build
