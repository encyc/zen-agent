"""Wave 2 parity tests: Sandbox/Memory controls, compaction event, worktree/goal HUD, lifecycle."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

from conftest import scripted_stream

from zenagent.agent.loop import AgentConfig, AgentState, agent_loop
from zenagent.agent.protocol import ToolResultAgent
from zenagent.app.chat import ChatController
from zenagent.app.commands.goal import _goal_status
from zenagent.app.commands.registry import AppServices, build_default_commands
from zenagent.app.commands.slash_args import argument_values
from zenagent.app.goal.state import GoalController, GoalLimits
from zenagent.app.models import ModelManager
from zenagent.app.sessions.manager import SessionManager
from zenagent.app.views import GoalView, ToolCallView
from zenagent.cli.acp.session import AcpSession
from zenagent.cli.main import _PlainOutput
from zenagent.cli.projectscmd import main as projects_main
from zenagent.cli.repl import _EventPrinter
from zenagent.cli.rpc.codec import serialize_event
from zenagent.cli.sessionscmd import main as sessions_main
from zenagent.cli.tui.screens.memory_manager import MemoryManager
from zenagent.cli.tui.status.segments import SEGMENTS, SegmentContext
from zenagent.cli.tui.widgets.goal_hud import GoalHud
from zenagent.cli.tui.widgets.tool_card import ToolCard
from zenagent.events import AgentEvent, CompactionNotice, RetryAttempt
from zenagent.types import AssistantMessage, TextContent, Usage, UserMessage


async def test_slash_sandbox_and_memory_on_off(runtime_factory, tmp_path, monkeypatch):
    from zenagent import settings

    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    settings.clear_cache()
    monkeypatch.delenv("ZENAGENT_SANDBOX", raising=False)

    runtime = await runtime_factory(stream_fn=scripted_stream([("text", "ok"), ("end", "stop")]))
    chat = ChatController(runtime)
    services = AppServices(
        runtime=runtime,
        chat=chat,
        models=ModelManager(runtime),
        sessions=SessionManager(runtime),
    )
    commands = build_default_commands(services)

    res_sbx = await commands.dispatch("sandbox", "read-only")
    assert "mode=read-only" in (res_sbx.message or "")
    assert settings.get_pref("sandbox_mode") == "read-only"

    monkeypatch.setenv("ZENAGENT_SANDBOX", "off")
    res_override = await commands.dispatch("sandbox", "status")
    assert "ZENAGENT_SANDBOX=off" in (res_override.message or "")

    assert runtime.memory_enabled is False
    res_on = await commands.dispatch("memory", "on")
    assert runtime.memory_enabled is True
    assert runtime.memory_source == "pref"
    assert res_on.message

    res_off = await commands.dispatch("memory", "off")
    assert runtime.memory_enabled is False
    assert res_off.message

    assert any(val == "workspace-write" for val, _ in argument_values("/sandbox"))
    assert any(val == "on" for val, _ in argument_values("/memory"))


def test_headless_plain_output_marks_sandbox_denied_and_compaction(capsys):
    buf = io.StringIO()
    printer = _PlainOutput(out=buf)
    res = ToolResultAgent(
        content=[TextContent(text="denied")],
        is_error=False,
        details={"exit_code": 1, "sandbox_denied": True},
    )
    printer(AgentEvent(type="tool_execution_end", tool_name="bash", result=res))
    assert printer.sandbox_denials == 1
    assert "[bash: sandbox-denied]" in buf.getvalue()

    printer(
        AgentEvent(
            type="context_compacted",
            compaction=CompactionNotice("auto_mid_run", 6, 10, 4),
        )
    )
    assert "compacted context" in capsys.readouterr().err
    assert "compacted context" not in buf.getvalue()


async def test_mid_run_compaction_emits_event_and_reaches_all_consumers(runtime_factory):
    # 1. Core agent_loop emits AgentEvent(type="compaction") when compact_context returns a list.
    from zenagent.agent.protocol import AgentTool

    async def noop_exec(cid, args, abort, on_update=None):
        return ToolResultAgent(content=[TextContent(text="done")])

    tool = AgentTool(name="ping", description="ping", parameters={}, execute=noop_exec)
    stream = scripted_stream(
        [("tool", ("c1", "ping", {})), ("end", "tool_use")],
        [("text", "all good"), ("end", "stop")],
    )
    state = AgentState()

    async def compactor(messages, usage):
        if len(messages) >= 2:
            return [messages[-1]]
        return None

    from zenagent.providers.catalog import Model
    from zenagent.providers.compat import CompatFlags
    from zenagent.types import Cost

    model = Model(
        id="m",
        provider="p",
        api="openai-completions",
        base_url="http://localhost",
        context_window=1000,
        max_tokens=100,
        reasoning=False,
        supports_vision=False,
        cost=Cost(),
        compat=CompatFlags(),
    )
    cfg = AgentConfig(
        model=model,
        system_prompt="",
        tools=[tool],
        stream_fn=stream,
        compact_context=compactor,
    )
    events = [ev async for ev in agent_loop("go", state, cfg)]
    compactions = [ev for ev in events if ev.type == "context_compacted"]
    assert len(compactions) == 1
    assert compactions[0].compaction is not None
    assert compactions[0].compaction.dropped_messages >= 1

    # 2. RPC codec serializes it cleanly.
    wire = serialize_event(compactions[0])
    assert wire["type"] == "context_compacted"
    assert wire["compaction_reason"] == "auto_mid_run"
    assert wire["after_messages"] == 1

    # 3. REPL printer prints compaction, retry_attempt, and worktree_branch.
    repl_out: list[str] = []
    printer = _EventPrinter(console=None, print_fn=repl_out.append)
    printer(compactions[0])
    msg = AssistantMessage(
        content=[], provider="p", model="m", usage=Usage(), stop_reason="error", error_message="503", timestamp=0
    )
    printer(AgentEvent(type="retry_attempt", retry=RetryAttempt(1, 2, 0.5, msg)))
    printer(
        AgentEvent(
            type="tool_execution_end",
            tool_call_id="t1",
            tool_name="task",
            result=ToolResultAgent(
                content=[TextContent(text="ok")],
                details={
                    "name": "worker",
                    "status": "done",
                    "worktree_branch": "zenagent/subagent/w-1",
                    "worktree_path": "/tmp/wt",
                    "worktree_files": ["a.py", "b.py"],
                },
            ),
        )
    )
    joined = "\n".join(repl_out)
    assert "compacted context" in joined
    assert "retrying (1/2)" in joined
    assert "zenagent/subagent/w-1" in joined

    # 4. ChatController adds a notice for TUI.
    runtime = await runtime_factory(stream_fn=scripted_stream([("text", "ok"), ("end", "stop")]))
    chat = ChatController(runtime)
    chat._on_event(compactions[0])
    assert any("compacted" in n.text for n in chat.take_notices())

    # 5. ACP session emits agent_thought_chunk.
    class FakeConn:
        def __init__(self):
            self.updates: list[dict] = []

        def notify(self, method, params):
            if method == "session/update":
                self.updates.append(params["update"])

    prepared = SimpleNamespace(
        runtime=runtime,
        broker=SimpleNamespace(set_confirm=lambda fn: None),
        chat=chat,
        services=SimpleNamespace(models=ModelManager(runtime)),
    )
    acp = AcpSession("s1", runtime.cwd, prepared, FakeConn())
    acp._on_event(compactions[0])
    assert any(
        u["sessionUpdate"] == "agent_thought_chunk" and "compacted" in u["content"]["text"]
        for u in acp.connection.updates
    )


def test_worktree_tool_card_and_goal_hard_budget_display():
    card = ToolCard(
        ToolCallView(
            call_id="t1",
            name="subagent",
            args_preview="",
            args={},
            status="done",
            details={
                "name": "auditor",
                "status": "done",
                "cost": 0.0123,
                "worktree_branch": "zenagent/subagent/auditor-1",
                "worktree_files": ["a.py"],
            },
        )
    )
    detail = card._family_detail()
    assert "wt:zenagent/subagent/auditor-1 (1 files)" in detail

    view = GoalView(
        objective="ship parity",
        status="active",
        check=None,
        turns_used=3,
        tokens_used=1500,
        wall_seconds=45.0,
        last_verdict=None,
        last_reason="",
        updated_at=0,
        max_turns=20,
        max_tokens=50000,
        max_wall_seconds=300.0,
    )
    status_text = _goal_status(view)
    assert "3/20" in status_text
    assert "1500/50000" in status_text
    assert "45/300" in status_text

    hud = GoalHud()
    hud.set_goal(view)
    assert "3/20" in hud.plain
    assert "1500/50000" in hud.plain

    ctrl = GoalController(limits=GoalLimits(max_turns=15, max_tokens=20000, max_wall_seconds=120.0))
    ctrl.set("test obj")
    snap = ctrl.snapshot()
    assert snap is not None
    assert (snap.max_turns, snap.max_tokens, snap.max_wall_seconds) == (15, 20000, 120.0)


def test_tui_sandbox_segment_and_memory_manager_title(tmp_path):
    from zenagent.agent.memory_store import MemoryStore

    seg = SEGMENTS["sandbox"](SegmentContext(status=SimpleNamespace(), width=80, path_max=40))
    assert seg is not None
    assert seg.plain.startswith("sbx:")

    store = MemoryStore(tmp_path)
    rt = SimpleNamespace(root=tmp_path, memory_enabled=False, memory_source="default", reconcile=lambda: None)
    mgr = MemoryManager(store, runtime=rt)
    assert "off (default)" in mgr._title_text()


def test_cli_sessions_and_projects_lifecycle_keyless(tmp_path, monkeypatch, capsys):
    from zenagent.agent.session import Session, unique_session_path

    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    monkeypatch.chdir(project_dir)

    sess = Session(unique_session_path(root=project_dir))
    sess._append_sync(UserMessage(content="hello", timestamp=0))
    sid = sess.path.stem

    assert sessions_main(["archive", sid]) == 0
    capsys.readouterr()
    assert sessions_main(["list", "--archived", "--json"]) == 0
    archived_rows = json.loads(capsys.readouterr().out)
    assert any(r["path"] == str(sess.path) and r["archived"] for r in archived_rows)

    assert sessions_main(["unarchive", sid]) == 0
    assert sessions_main(["delete", sid]) == 2  # requires --yes
    assert sessions_main(["delete", sid, "--yes"]) == 0
    assert not sess.path.exists()

    # Create another session and test zen projects list / delete
    sess2 = Session(unique_session_path(root=project_dir))
    sess2._append_sync(UserMessage(content="second", timestamp=0))
    capsys.readouterr()
    assert projects_main(["list", "--json"]) == 0
    proj_rows = json.loads(capsys.readouterr().out)
    assert any(r["sessions"] >= 1 for r in proj_rows)

    assert projects_main(["delete", str(project_dir)]) == 2
    assert projects_main(["delete", str(project_dir), "--yes"]) == 0
    assert not sess2.path.exists()


async def test_slash_sessions_switch_archive_delete(runtime_factory, tmp_path):
    from zenagent.agent.session import Session, unique_session_path

    runtime = await runtime_factory(stream_fn=scripted_stream([("text", "ok"), ("end", "stop")]))
    chat = ChatController(runtime)
    services = AppServices(
        runtime=runtime,
        chat=chat,
        models=ModelManager(runtime),
        sessions=SessionManager(runtime),
    )
    commands = build_default_commands(services)

    other = Session(unique_session_path(root=runtime.root))
    other._append_sync(UserMessage(content="saved earlier", timestamp=0))

    res_arch = await commands.dispatch("sessions", f"archive {other.path.stem}")
    assert "archived:" in (res_arch.message or "")

    res_list_arch = await commands.dispatch("sessions", "archived")
    assert other.path.name in (res_list_arch.message or "")

    res_unarch = await commands.dispatch("sessions", f"unarchive {other.path.stem}")
    assert "unarchived:" in (res_unarch.message or "")

    res_sw = await commands.dispatch("sessions", f"switch {other.path.stem}")
    assert res_sw.reset_transcript is True
    assert runtime.session.path == other.path
