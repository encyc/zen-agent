"""Runtime: frontend-agnostic assembly of agent, session, tools and MCP."""

import pytest

from zenagent.agent import Agent
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.core import Runtime, RuntimeOptions


def _options() -> RuntimeOptions:
    return RuntimeOptions(
        profile=AgentProfile(mcp=False, skills=False, templates=False)
    )


async def test_bootstrap_wires_agent_and_session(runtime_factory, app_env):
    runtime = await runtime_factory()

    assert isinstance(runtime.agent, Agent)
    assert runtime.agent.tools, "built-in tools must be wired"
    assert runtime.session.path.parent == app_env / "sessions"
    assert runtime.agent.model.provider == "deepseek"


async def test_close_is_idempotent(runtime_factory):
    runtime = await runtime_factory()
    await runtime.close()
    await runtime.close()


async def test_context_files_are_injected(runtime_factory, app_env, monkeypatch):
    monkeypatch.chdir(app_env)
    (app_env / "AGENTS.md").write_text("PROJECT RULE: use tabs.")
    runtime = await runtime_factory()
    assert "PROJECT RULE: use tabs." in runtime.agent.system_prompt


async def test_bootstrap_still_requires_a_key_by_default(app_env, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    with pytest.raises(RuntimeError, match="missing API key"):
        await Runtime.bootstrap(_options())


async def test_bootstrap_can_open_a_keyless_workbench(app_env, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    runtime = await Runtime.bootstrap(_options(), allow_missing_key=True)
    try:
        assert runtime.missing_api_key == "DEEPSEEK_API_KEY"
        assert runtime.agent.api_key == ""
        assert runtime.model is not None and runtime.model.id.endswith("flash")
    finally:
        await runtime.close()


async def test_reload_api_key_adopts_a_key_saved_in_the_app(app_env, monkeypatch):
    from zenagent import settings

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    runtime = await Runtime.bootstrap(_options(), allow_missing_key=True)
    try:
        assert runtime.reload_api_key() is False, "nothing to adopt yet"

        settings.set_api_key("DEEPSEEK_API_KEY", "sk-saved")

        assert runtime.reload_api_key() is True
        assert runtime.agent.api_key == "sk-saved"
        assert runtime.missing_api_key is None
    finally:
        await runtime.close()


def test_public_embedding_api_is_importable():
    from zenagent.app import (  # noqa: F401
        ChatController,
        CommandRegistry,
        ModelManager,
        PermissionBroker,
        Runtime,
        SessionManager,
    )


async def test_switch_session_can_carry_todo_state(runtime_factory, tmp_path):
    from zenagent.agent.session import unique_session_path
    from zenagent.tools.todo import load_todo_phases, save_todo_phases

    runtime = await runtime_factory()
    old_path = runtime.session.path
    phases = [
        {"name": "work", "tasks": [{"content": "one", "status": "completed"}]}
    ]
    save_todo_phases(old_path, phases)

    new_path = unique_session_path()
    await runtime.switch_session(new_path, carry_todos=True)
    assert load_todo_phases(new_path) == phases
    assert runtime.todo_tool is not None


async def test_switch_session_without_carry_starts_empty(runtime_factory, tmp_path):
    from zenagent.tools.todo import load_todo_phases, save_todo_phases

    runtime = await runtime_factory()
    save_todo_phases(
        runtime.session.path,
        [{"name": "work", "tasks": [{"content": "one", "status": "pending"}]}],
    )
    new_path = tmp_path / "other-session.jsonl"
    await runtime.switch_session(new_path)
    assert load_todo_phases(new_path) == []


async def test_switch_session_restores_the_last_request_usage(runtime_factory):
    """Compaction and context math read the guard, so a resume must reseed it
    from the loaded transcript instead of leaving the last request unknown."""
    from zenagent.agent.session import Session, unique_session_path
    from zenagent.app.chat import ChatController
    from zenagent.types import AssistantMessage, TextContent, Usage

    runtime = await runtime_factory()
    path = unique_session_path()
    await Session(path).append(
        AssistantMessage(
            content=[TextContent(text="hi")],
            provider="p",
            model="m",
            usage=Usage(input=900, output=30, cache_read=800),
            stop_reason="stop",
            timestamp=1,
        )
    )

    await runtime.switch_session(path)

    assert runtime.guard.last_usage is not None
    assert runtime.guard.last_usage.input == 900
    assert ChatController(runtime).status.context_used == 930


async def test_bootstrap_resume_seeds_the_last_request_usage(runtime_factory):
    """``--resume`` loads the transcript before any live request; the guard
    must start from that transcript too."""
    from zenagent.agent.session import Session, unique_session_path
    from zenagent.app.chat import ChatController
    from zenagent.types import AssistantMessage, TextContent, Usage

    path = unique_session_path()
    await Session(path).append(
        AssistantMessage(
            content=[TextContent(text="hi")],
            provider="p",
            model="m",
            usage=Usage(input=900, output=30, cache_read=800),
            stop_reason="stop",
            timestamp=1,
        )
    )

    runtime = await runtime_factory(resume=path)

    assert runtime.guard.last_usage is not None
    assert runtime.guard.last_usage.input == 900
    assert ChatController(runtime).status.context_used == 930


async def test_switch_session_seeds_usage_dialect_from_message_provider(
    runtime_factory,
):
    from zenagent.agent.session import Session, unique_session_path
    from zenagent.app.chat import ChatController
    from zenagent.types import AssistantMessage, TextContent, Usage

    runtime = await runtime_factory()
    path = unique_session_path()
    await Session(path).append(
        AssistantMessage(
            content=[TextContent(text="hi")],
            provider="kimi",
            model="kimi-k2-thinking",
            usage=Usage(input=100, cache_read=1800, cache_write=100, output=50),
            stop_reason="stop",
            timestamp=1,
        )
    )

    await runtime.switch_session(path)

    assert runtime.guard.last_usage_api == "anthropic-messages"
    assert ChatController(runtime).status.context_used == 2050


async def test_bootstrap_resume_uses_message_provider_dialect(runtime_factory):
    from zenagent.agent.session import Session, unique_session_path
    from zenagent.app.chat import ChatController
    from zenagent.types import AssistantMessage, TextContent, Usage

    path = unique_session_path()
    await Session(path).append(
        AssistantMessage(
            content=[TextContent(text="hi")],
            provider="kimi",
            model="kimi-k2-thinking",
            usage=Usage(input=100, cache_read=1800, cache_write=100, output=50),
            stop_reason="stop",
            timestamp=1,
        )
    )

    runtime = await runtime_factory(resume=path)

    assert runtime.guard.last_usage_api == "anthropic-messages"
    assert ChatController(runtime).status.context_used == 2050


async def test_two_runtimes_share_the_job_manager_until_the_last_closes(runtime_factory):
    from zenagent.tools.jobs import get_job_manager

    first = await runtime_factory()
    second = await runtime_factory()
    manager = get_job_manager()
    job = await manager.start("sleep 2", timeout_s=10)

    await first.close()
    assert get_job_manager() is manager, "one Runtime close must not kill shared jobs"
    assert manager.snapshot(job.id) is not None

    await second.close()
    assert get_job_manager() is not manager, "last close disposes the manager"


# ---------------------------------------------------------------------------
# v0.4.1: oversized tool results spill to the *current* session's artifacts
# ---------------------------------------------------------------------------


async def test_bootstrap_wires_an_artifact_sink(runtime_factory):
    runtime = await runtime_factory()

    assert callable(runtime.agent.artifact_sink)
    path = runtime.agent.artifact_sink("bash", "payload")
    assert path is not None
    assert (
        path.parent
        == runtime.session.path.parent / "artifacts" / runtime.session.path.stem
    )
    assert path.read_text(encoding="utf-8") == "payload"


async def test_artifact_sink_follows_the_session_switch(runtime_factory):
    from zenagent.agent.session import unique_session_path

    runtime = await runtime_factory()
    first = runtime.agent.artifact_sink("bash", "from the first session")
    assert first is not None
    assert first.read_text(encoding="utf-8") == "from the first session"

    new_path = unique_session_path()
    await runtime.switch_session(new_path)
    second = runtime.agent.artifact_sink("bash", "from the new session")

    assert second is not None
    assert second.parent == new_path.parent / "artifacts" / new_path.stem
    assert second.read_text(encoding="utf-8") == "from the new session"


async def test_assigning_the_session_directly_retargets_the_sink(runtime_factory):
    """The TUI retry/compaction paths assign ``runtime.session`` directly."""
    from zenagent.agent.session import Session, unique_session_path

    runtime = await runtime_factory()
    new_path = unique_session_path()
    runtime.session = Session(new_path)

    path = runtime.agent.artifact_sink("bash", "payload")
    assert path is not None
    assert path.parent == new_path.parent / "artifacts" / new_path.stem


async def test_runtime_exposes_a_read_only_task_tool(runtime_factory):
    runtime = await runtime_factory()
    tools = {tool.name: tool for tool in runtime._base_tools}
    assert "subagent" in tools and "todo" in tools
    subagent = tools["subagent"]
    assert subagent.approval == "read"
    assert subagent.execution_mode == "parallel"
    # Outside auto the child tool set is the parent's read tools minus the
    # denylist; time travel and session state never reach the child.
    from zenagent.subagent.policy import child_tool_names

    child = child_tool_names(list(runtime._base_tools))
    assert child <= {name for name, tool in tools.items() if tool.approval == "read"}
    assert not child & {"subagent", "subagent_control", "ask", "todo", "rewind"}
    assert "write_file" not in child and "bash" not in child
    assert "memory" not in child and "checkpoint" not in child
    # In auto the child mirrors the parent's active set (minus the denylist).
    auto_child = child_tool_names(list(runtime._base_tools), auto=True)
    assert "write_file" in auto_child and "bash" in auto_child
    assert not auto_child & {"subagent", "subagent_control", "ask", "todo", "rewind"}
    assert "memory" not in auto_child and "checkpoint" not in auto_child


async def test_switching_sessions_rebinds_the_task_tool(runtime_factory):
    runtime = await runtime_factory()
    subagent_tools = runtime.subagent_tools
    assert subagent_tools is not None
    bound: list = []
    original = subagent_tools.bind_session
    object.__setattr__(
        subagent_tools,
        "bind_session",
        lambda path: (bound.append(path), original(path))[1],
    )

    new_path = runtime.session.path.parent / "rebound.jsonl"
    await runtime.switch_session(new_path)

    assert bound and bound[-1] == new_path


async def test_bootstrap_creates_a_write_journal(runtime_factory):
    runtime = await runtime_factory()
    assert runtime.journal is not None
    assert runtime.agent.after_tool_call is not None


async def test_bootstrap_respects_disabled_backups(monkeypatch, app_env):
    from zenagent.config import UserConfig

    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *args, **kwargs: UserConfig(default_model="deepseek/deepseek-flash", backup_enabled=False),
    )
    runtime = await Runtime.bootstrap(_options(), stream_fn=None)
    try:
        assert runtime.journal is None
    finally:
        await runtime.close()


async def test_bootstrap_carries_guard_policy_options(runtime_factory, tmp_path):
    runtime = await runtime_factory(
        allow_outside=[str(tmp_path / "outside")],
        allow_destructive=True,
        allow_protected=True,
    )
    assert runtime.gate is not None
    allow_outside = [str(path) for path in runtime.gate.policy.allow_outside]
    assert str(tmp_path / "outside") in allow_outside
    assert runtime.gate.policy.allow_destructive
    assert runtime.gate.policy.allow_protected


def _echo_stream():
    import time

    from zenagent.events import AssistantEvent
    from zenagent.types import AssistantMessage, TextContent, Usage

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="ok")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=int(time.time()),
        )
        yield AssistantEvent(type="start", partial=partial)
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


async def test_runtime_writes_trace_and_metrics(runtime_factory, tmp_path):
    trace = tmp_path / "trace.jsonl"
    metrics = tmp_path / "metrics.jsonl"
    runtime = await runtime_factory(
        stream_fn=_echo_stream(), trace=trace, metrics=metrics
    )

    await runtime.agent.prompt("hi")

    assert trace.read_text(encoding="utf-8").strip()
    assert metrics.read_text(encoding="utf-8").strip()
    assert runtime.trace_path == str(trace)


async def test_runtime_auto_compact_is_configurable(runtime_factory):
    runtime = await runtime_factory(auto_compact=False)
    assert runtime.auto_compact is False


async def test_bootstrap_accepts_an_api_key_override(app_env, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    options = RuntimeOptions(
        profile=AgentProfile(mcp=False, skills=False, templates=False),
        api_key="override-key",
    )

    runtime = await Runtime.bootstrap(options)

    try:
        assert runtime.agent.api_key == "override-key"
    finally:
        await runtime.close()


async def test_custom_tools_override_the_composed_tool_set(runtime_factory):
    from zenagent.tools.fs import READ_FILE

    runtime = await runtime_factory(tools=[READ_FILE])

    assert [tool.name for tool in runtime.agent.tools] == ["read_file"]


async def test_mcp_manager_receives_the_retry_interval(runtime_factory, monkeypatch):
    captured: dict = {}

    class FakeManager:
        def __init__(self, configs, retry_interval_s=10.0):
            captured["interval"] = retry_interval_s

        async def start(self):
            return []

        def tool_defs(self):
            return []

        async def close(self):
            return None

    monkeypatch.setattr("zenagent.app.runtime.plugin_wiring.McpManager", FakeManager)
    monkeypatch.setattr(
        "zenagent.app.runtime.plugin_wiring.load_mcp_config", lambda *a, **k: {"srv": object()}
    )

    await runtime_factory(mcp=True, mcp_retry_interval_s=0.25)

    assert captured["interval"] == 0.25


async def test_bootstrap_wires_the_task_budget_from_config(
    runtime_factory, app_env, monkeypatch
):
    """Runtime-based frontends (TUI, REPL, RPC) all get ``[subagent]`` for free."""
    from zenagent.app.runtime.assembly import (
        build_subagent_tools as real_build_subagent_tools,
    )
    from zenagent.config import UserConfig
    from zenagent.subagent.config import SubagentLimits

    captured: dict = {}

    def capture(**kwargs):
        captured.update(kwargs)
        return real_build_subagent_tools(**kwargs)

    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *args, **kwargs: UserConfig(
            default_model="deepseek/deepseek-flash",
            subagent_timeout_s=120,
            subagent_max_transcript_bytes=4096,
            subagent_max_transcript_file_bytes=2048,
        ),
    )
    monkeypatch.setattr("zenagent.app.runtime.assembly.build_subagent_tools", capture)

    await runtime_factory()

    assert "max_turns" not in captured and "max_cost" not in captured
    cfg = captured["get_config"]()
    assert cfg.timeout_s == 120
    assert callable(captured["live_tools"]) and callable(captured["mode"])
    assert callable(captured["resolve_model"])
    assert cfg.limits == SubagentLimits(
        keep_transcripts=64, max_total_bytes=4096, max_file_bytes=2048
    )


async def test_legacy_default_model_boots_with_a_warning(
    runtime_factory, app_env, monkeypatch
):
    """A 0.15.2 config keeps booting; resolving the bare default is silent.

    2026-12-25: the warning left the startup path (it fired on every run for
    a config that resolves identically every time); `zen doctor` shows the
    pinned form instead.
    """
    from zenagent.config import UserConfig

    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *args, **kwargs: UserConfig(default_model="deepseek-flash"),
    )

    runtime = await runtime_factory()

    assert runtime.agent.model.provider == "deepseek"
    assert runtime.agent.model.id == "deepseek-flash"
    assert not any("default_model" in warning for warning in runtime.warnings)


async def test_subagent_follows_the_switched_provider(runtime_factory, monkeypatch):
    """A /model switch must reach the next child, not just the parent."""
    from zenagent.app.models import ModelManager
    from zenagent.events import AssistantEvent
    from zenagent.types import AssistantMessage, TextContent, Usage

    monkeypatch.setenv("OPENCODE_API_KEY", "oc-key")
    seen: list[tuple[str, str]] = []

    async def stream(model, messages, tools, options):
        seen.append((model.provider, model.id))
        partial = AssistantMessage(
            content=[],
            provider=model.provider,
            model=model.id,
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        partial.content = [TextContent("done")]
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    runtime = await runtime_factory(stream_fn=stream)
    switched = ModelManager(runtime).switch("opencode-go/deepseek-v4-pro")
    assert switched.ok, switched.reason

    result = await runtime.subagent_tools.subagent.execute("c1", {"prompt": "probe", "name": "Probe"})

    assert result.details["model"] == "opencode-go/deepseek-v4-pro"
    assert seen[-1] == ("opencode-go", "deepseek-v4-pro")


async def test_bootstrap_hands_the_permission_gate_to_the_task_tool(
    runtime_factory, app_env, monkeypatch
):
    """A child agent consults the same gate as its parent (no policy bypass)."""
    from zenagent.app.permissions import PermissionBroker
    from zenagent.app.runtime.agent_profile import AgentProfile
    from zenagent.app.runtime.assembly import (
        build_subagent_tools as real_build_subagent_tools,
    )
    from zenagent.app.runtime.core import Runtime, RuntimeOptions

    captured: dict = {}

    def capture(**kwargs):
        captured.update(kwargs)
        return real_build_subagent_tools(**kwargs)

    monkeypatch.setattr("zenagent.app.runtime.assembly.build_subagent_tools", capture)

    runtime = await runtime_factory()
    assert captured["before_tool_call"] == runtime.gate.before_tool_call

    broker = PermissionBroker.wrap(runtime.gate)
    brokered = await Runtime.bootstrap(
        RuntimeOptions(profile=AgentProfile(mcp=False, skills=False, templates=False)),
        gate=broker,
    )
    try:
        assert captured["before_tool_call"] == broker.before_tool_call
        assert brokered.gate is broker
    finally:
        await brokered.close()


async def test_runtime_writes_tool_end_without_a_chat_controller(runtime_factory):
    """``zen -p`` never builds a ChatController: the runtime owns the record."""
    from conftest import tool_then_text_stream

    runtime = await runtime_factory(stream_fn=tool_then_text_stream())

    await runtime.agent.prompt("read the readme")

    session = runtime.session
    session.ensure_loaded()
    tool_ends = [record for record in session.records if record.get("type") == "tool_end"]
    assert [record["call_id"] for record in tool_ends] == ["c1"]
    assert tool_ends[0]["tool_name"] == "read_file"
    assert isinstance(tool_ends[0].get("duration_ms"), int)


async def test_bootstrap_honours_read_only_even_in_auto_mode(runtime_factory):
    """``-p --mode auto --read-only`` must still refuse writes."""
    runtime = await runtime_factory(mode="auto", read_only=True)

    assert runtime.gate.read_only is True
    verdict = await runtime.gate.before_tool_call(
        "write_file", {"path": "blocked.txt", "content": "x"}
    )
    assert verdict is not None and verdict.get("block") is True
async def test_a_launch_with_no_conversation_never_creates_a_session_file(runtime_factory):
    """A session exists in memory from bootstrap; only a real message gives it
    a file, so an idle launch (even one that is killed) leaves nothing to list."""
    runtime = await runtime_factory()
    path = runtime.session.path
    assert not path.exists(), "bootstrap must not materialize the session"

    await runtime.close()

    assert not path.exists()


async def test_the_first_message_materializes_the_session(runtime_factory):
    from zenagent.types import UserMessage

    runtime = await runtime_factory()
    path = runtime.session.path
    assert not path.exists()

    await runtime.session.append(UserMessage(content="hello", timestamp=1))

    lines = path.read_text(encoding="utf-8").splitlines()
    assert '"type": "session"' in lines[0]
    assert '"type": "mode"' in lines[1]
    assert '"role": "user"' in lines[2]


async def test_a_session_with_a_message_is_kept(runtime_factory):
    from zenagent.types import UserMessage

    runtime = await runtime_factory()
    await runtime.session.append(UserMessage(content="hello", timestamp=1))
    path = runtime.session.path

    await runtime.close()

    assert path.is_file()


async def test_a_resumed_empty_session_is_not_deleted(runtime_factory):
    """Files that existed before this process are never ours to remove."""
    from zenagent.agent.session import Session, unique_session_path

    path = unique_session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")

    runtime = await runtime_factory(resume=path)
    await runtime.close()

    assert path.is_file()
    assert Session(path).messages == []


async def test_deleting_the_current_session_starts_a_droppable_one(runtime_factory):
    """/delete attaches a fresh session; quitting right after must not add a file."""
    from zenagent.app.sessions.manager import SessionManager

    runtime = await runtime_factory()
    manager = SessionManager(runtime)
    doomed = runtime.session.path
    manager.delete(doomed)

    fresh = runtime.session.path
    await runtime.close()

    assert not fresh.exists()


async def test_an_abandoned_empty_session_is_dropped_too(runtime_factory):
    """Starting fresh, then resuming another session, must not orphan the first."""
    from zenagent.agent.session import Session, unique_session_path
    from zenagent.types import UserMessage

    other = unique_session_path()
    await Session(other).append(UserMessage(content="kept", timestamp=1))

    runtime = await runtime_factory()
    abandoned = runtime.session.path
    await runtime.switch_session(other)

    await runtime.close()

    assert not abandoned.exists(), "the launch's own empty file goes away"
    assert other.is_file(), "a session with a message is never touched"


async def test_explicit_root_scopes_the_runtime(runtime_factory, tmp_path):
    root = tmp_path / "project"
    (root / ".git").mkdir(parents=True)
    nested = root / "src"
    nested.mkdir()

    runtime = await runtime_factory(root=nested)

    assert runtime.cwd == nested.resolve()
    assert runtime.root == root.resolve()
    assert runtime.memory_store is not None
    assert runtime.memory_store.root == root.resolve()
    assert runtime.gate.policy.workspace == root.resolve()
    assert f"Working directory: {nested.resolve()}" in runtime.agent.system_prompt


async def test_bootstrap_rejects_a_missing_root(tmp_path):
    missing = tmp_path / "gone"
    with pytest.raises(RuntimeError, match="project root is not a directory"):
        await Runtime.bootstrap(
            RuntimeOptions(
                root=missing,
                profile=AgentProfile(mcp=False, skills=False, templates=False),
            )
        )


async def test_status_reports_the_runtime_cwd(runtime_factory, tmp_path):
    from zenagent.app.chat import ChatController

    runtime = await runtime_factory(root=tmp_path)

    assert ChatController(runtime).status.cwd == str(tmp_path.resolve())


async def test_session_persist_failure_surfaces_as_a_notice(runtime_factory, monkeypatch):
    """P1-8: a failed transcript write must not vanish into stderr.

    The in-memory transcript and the JSONL diverged silently before: the run
    "succeeded", the ledger said done, and resume lost the turn. The failure
    now lands on the notice channel the chat listens to.
    """
    runtime = await runtime_factory(stream_fn=_echo_stream())

    notices: list[str] = []
    runtime.error_notice_listeners.append(notices.append)

    async def broken_append(message):
        raise OSError("disk full")

    monkeypatch.setattr(runtime.session, "append", broken_append)

    await runtime.agent.prompt("hi")

    # agent_end carries every new message of the turn; each write attempt
    # that fails must surface exactly one notice.
    assert runtime.persist_failures >= 1
    assert len(notices) == runtime.persist_failures
    assert "disk full" in notices[-1]


async def test_switch_refuses_before_aborting_current_run(runtime_factory, tmp_path):
    """P2: the lease check must be a hold, not a peek, and precede the abort.

    ensure_session_free peeked the in-process registry; a foreign PROCESS's
    flock was invisible until the setter's bind — after this run had already
    been aborted (audit P2). The preflight now takes the lease, and a busy
    target fails while the run is alive.
    """
    import asyncio
    import json as json_mod
    import subprocess
    import sys

    from zenagent.app.sessions import lease as lease_mod
    from zenagent.types import TextContent, UserMessage

    runtime = await runtime_factory(stream_fn=_echo_stream())
    other = tmp_path / "other.jsonl"
    other.write_text(
        json_mod.dumps(
            UserMessage(content=[TextContent(text="x")], timestamp=0).to_json()
        )
        + "\n",
        encoding="utf-8",
    )

    def _hold_lock():
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import fcntl,sys,time; f=open(sys.argv[1],'w'); "
                    "fcntl.flock(f, fcntl.LOCK_EX); print('ok', flush=True); "
                    "time.sleep(30)"
                ),
                str(lease_mod._lock_path(other)),
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        return proc, proc.stdout.readline().strip()

    proc, held = await asyncio.to_thread(_hold_lock)
    try:
        assert held == "ok"  # the foreign lock is held

        aborts = []
        runtime.agent.abort = lambda: aborts.append(1)

        with pytest.raises(lease_mod.SessionLeaseBusy):
            await runtime.switch_session(other)
        assert aborts == []  # the current run was never touched
    finally:
        # Reap the child: a Popen left running is queued in subprocess._active
        # when it is collected, and the next Popen() anywhere in the process
        # calls _cleanup() -> waitpid() on that pid. If the kernel has reused
        # the pid for an asyncio child, the cleanup steals its exit status and
        # asyncio reports exit code 255 ("Unknown child process pid").
        proc.kill()
        proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()


async def test_armed_rewind_persists_a_branch_the_resume_replays(runtime_factory):
    """A durable rewind: the projection and the resumed view never drift."""
    from zenagent.app.sessions import records
    from zenagent.types import UserMessage

    runtime = await runtime_factory()
    messages = [
        UserMessage(content=text, timestamp=1) for text in ("a", "b", "c", "d")
    ]
    for message in messages:
        await runtime.session.append(message)
    runtime.agent.replace_messages(messages)

    runtime.rewind.checkpoint(2, "goal")
    assert runtime.rewind.arm(4, "learnings", "c1") is None

    projected = await runtime._transform_context(messages)
    expected = ["a", "b", "[rewind] goal: goal\n\nlearnings"]
    assert [m.content for m in projected] == expected

    # the replayed view equals the in-memory projection
    resumed = records.open_session(runtime.session.path).load()
    assert [m.content for m in resumed] == expected

    # the rewind is persisted once: a second request appends nothing
    await runtime._transform_context(messages)
    again = records.open_session(runtime.session.path).load()
    assert [m.content for m in again] == expected


async def test_rewind_persist_failure_never_breaks_the_request(runtime_factory):
    """A failing disk must not kill the run (the persist-subscriber discipline)."""
    from zenagent.app.sessions import records
    from zenagent.types import UserMessage

    runtime = await runtime_factory()
    messages = [
        UserMessage(content=text, timestamp=1) for text in ("a", "b", "c", "d")
    ]
    for message in messages:
        await runtime.session.append(message)
    runtime.agent.replace_messages(messages)

    async def failing_append(message):
        raise OSError("disk full")

    runtime.rewind.checkpoint(2, "goal")
    assert runtime.rewind.arm(4, "learnings", "c1") is None

    original_append = runtime.session.append
    runtime.session.append = failing_append  # type: ignore[method-assign]
    try:
        projected = await runtime._transform_context(messages)
    finally:
        runtime.session.append = original_append  # type: ignore[method-assign]

    # the request still gets the in-memory projection
    assert [m.content for m in projected][-1].startswith("[rewind]")
    # the record landed (append_meta swallows its own failures); the report
    # write failed, so the replay degrades to the head — valid, no orphans
    replay = records.open_session(runtime.session.path).load()
    assert [m.content for m in replay] == ["a", "b"]

    # persistence is attempted once: a second request writes no duplicate
    await runtime._transform_context(messages)
    again = records.open_session(runtime.session.path).load()
    assert [m.content for m in again] == ["a", "b"]


# -- durable rewind under the real loop --------------------------------------
#
# The review-focus invariant is "the resumed view equals the live view". The
# tests below exercise the shapes production actually uses: a request carries a
# SystemMessage the transcript does not have, and the run's messages reach the
# file only when it ends — so the branch record must still address the file.

def _unpaired(messages):
    """Tool calls without a result, and results without a call."""
    from zenagent.types import AssistantMessage, ToolCall, ToolResultMessage

    calls = {
        block.id
        for message in messages
        if isinstance(message, AssistantMessage)
        for block in message.content
        if isinstance(block, ToolCall)
    }
    results = {
        message.tool_call_id
        for message in messages
        if isinstance(message, ToolResultMessage)
    }
    return calls - results, results - calls


async def test_transform_context_projects_in_transcript_space(runtime_factory):
    from zenagent.types import SystemMessage, UserMessage

    runtime = await runtime_factory()
    transcript = [UserMessage(content=text, timestamp=1) for text in ("a", "b", "c", "d")]
    for message in transcript:
        await runtime.session.append(message)
    runtime.agent.replace_messages(list(transcript))
    runtime.rewind.checkpoint(2, "goal")  # keep a, b
    assert runtime.rewind.arm(4, "learnings", "c1") is None

    # the loop always prepends the system prompt to the request
    request = [SystemMessage(content="sys", timestamp=0), *runtime.agent.messages]
    projected = await runtime._transform_context(request)

    assert projected[0].content == "sys"
    assert [m.content for m in projected[1:]] == [
        "a",
        "b",
        "[rewind] goal: goal\n\nlearnings",
    ]
    from zenagent.app.sessions import records

    resumed = records.open_session(runtime.session.path).load()
    assert [m.content for m in resumed] == ["a", "b", "[rewind] goal: goal\n\nlearnings"]
    assert [m.content for m in runtime.agent.messages] == [
        m.content for m in resumed
    ]


async def test_durable_rewind_matches_the_live_transcript(runtime_factory):
    """Checkpoint and rewind inside one run, persisted through the real loop."""
    from conftest import scripted_stream

    from zenagent.app.sessions import records

    stream = scripted_stream(
        [("tool", ("k1", "checkpoint", {"goal": "find the bug"})), ("end", "tool_use")],
        [("tool", ("k2", "rewind", {"report": "bug is in parser.py"})), ("end", "tool_use")],
        [("text", "fixed it"), ("end", "stop")],
    )
    runtime = await runtime_factory(stream_fn=stream)
    await runtime.agent.prompt("investigate the crash")

    live = [str(getattr(m, "content", "")) for m in runtime.agent.messages]
    resumed = [
        str(getattr(m, "content", ""))
        for m in records.open_session(runtime.session.path).load()
    ]
    assert resumed == live
    assert any("[rewind]" in text for text in live), "the report survives"
    assert not any("rewind armed" in text for text in live), (
        "the abandoned round is gone from the live view"
    )
    # neither the transcript nor the request that followed the rewind may carry
    # a tool call without its result (the provider rejects it)
    assert _unpaired(runtime.agent.messages) == (set(), set())
    assert _unpaired(stream.requests[2]) == (set(), set())


async def test_durable_rewind_writes_the_record_after_the_run_messages(runtime_factory):
    """File order: run messages, branch record, report, then what follows."""
    import json
    import pathlib

    from conftest import scripted_stream

    stream = scripted_stream(
        [("tool", ("k1", "checkpoint", {"goal": "g"})), ("end", "tool_use")],
        [("tool", ("k2", "rewind", {"report": "r"})), ("end", "tool_use")],
        [("text", "after"), ("end", "stop")],
    )
    runtime = await runtime_factory(stream_fn=stream)
    await runtime.agent.prompt("go")

    lines = [
        json.loads(line)
        for line in pathlib.Path(runtime.session.path).read_text().splitlines()
    ]
    kinds = [line.get("type") or line.get("role") for line in lines]
    branch_at = kinds.index("branch")
    record = lines[branch_at]
    # head = prompt + the checkpoint round (call and result); the rewind call
    # is the abandoned span, and its result is dropped as an orphan
    assert record["cut"] == 3 and record["skip"] == 1
    # the record addresses the file: the run's messages were flushed first
    assert kinds.index("toolResult") < branch_at
    assert kinds[branch_at + 1] == "user", "the report follows its record"
    assert kinds[-1] == "run_end", "the run boundary still closes the file"


async def test_runtime_guard_mounts_rewind_as_pipeline_stage(runtime_factory):
    from zenagent.context_pipeline import ContextPipeline

    runtime = await runtime_factory()
    assert isinstance(runtime.guard, ContextPipeline)
    assert len(runtime.guard.stages) == 1


async def test_switch_session_to_empty_clears_stale_guard_usage(runtime_factory):
    from zenagent.types import Usage

    runtime = await runtime_factory()
    runtime.guard.last_usage = Usage(input=900)
    runtime.guard.last_usage_api = "anthropic-messages"

    await runtime.switch_session(None)

    assert runtime.guard.last_usage is None
    assert runtime.guard.last_usage_api == ""

