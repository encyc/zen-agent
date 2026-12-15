"""Wave 3 parity tests: GoalRunner + headless --goal, Metrics/Rewind/Restore wire ops, slash_args, stdin."""

from __future__ import annotations

import io
import json

from conftest import scripted_stream

from zenagent.app.chat import ChatController
from zenagent.app.commands.registry import AppServices, build_default_commands
from zenagent.app.commands.slash_args import argument_values
from zenagent.app.goal.runner import GoalRunner
from zenagent.app.goal.state import GoalLimits, GoalVerdict
from zenagent.app.models import ModelManager
from zenagent.app.sessions.manager import SessionManager
from zenagent.cli import main as cli_main
from zenagent.cli.rpc import RpcServer


async def test_goal_runner_completes_multi_turn_and_enforces_default_cap(
    runtime_factory, monkeypatch
):
    monkeypatch.delenv("ZENAGENT_GOAL_MAX_TURNS", raising=False)
    stream = scripted_stream(
        [("text", "round 1"), ("end", "stop")],
        [("text", "round 2 done"), ("end", "stop")],
    )
    runtime = await runtime_factory(stream_fn=stream)

    verdicts = [GoalVerdict("not_met", "need more"), GoalVerdict("met", "verified")]

    class FakeVerifier:
        async def verify(self, goal, ctx):
            return verdicts.pop(0)

    runtime.goal.configure(limits=GoalLimits(), verifier=FakeVerifier())
    runner = GoalRunner(runtime)
    view = await runner.run_to_completion("finish feature", default_max_turns=20)
    assert view is not None
    assert view.status == "complete"
    assert view.turns_used == 2
    assert view.max_turns == 20


async def test_goal_runner_stops_at_budget_and_blocks_untrusted_persisted_check(
    runtime_factory, monkeypatch
):
    monkeypatch.delenv("ZENAGENT_GOAL_MAX_TURNS", raising=False)
    stream = scripted_stream(
        [("text", "try 1"), ("end", "stop")],
        [("text", "try 2"), ("end", "stop")],
    )
    runtime = await runtime_factory(stream_fn=stream)

    class AlwaysNotMet:
        async def verify(self, goal, ctx):
            return GoalVerdict("not_met", "still failing")

    runtime.goal.configure(limits=GoalLimits(), verifier=AlwaysNotMet())
    view = await GoalRunner(runtime).run_to_completion("never met", default_max_turns=2)
    assert view is not None
    assert view.status == "budget_limited"
    assert view.turns_used == 2

    # Persisted shell check stays paused unless explicitly trusted.
    runtime.goal.set("checked task", check="echo ok")
    runtime.goal.pause()
    runtime.goal._trusted_checks.clear()
    paused_view = await GoalRunner(runtime).run_to_completion(
        None, resume_existing=True, trust_persisted_check=False
    )
    assert paused_view is not None
    assert paused_view.status == "paused"


def test_headless_stdin_dash_reads_prompt_and_rejects_empty(
    monkeypatch, capsys
):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    rc_empty = cli_main.main(["-p", "-", "--json"])
    assert rc_empty == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "stdin" in (payload["error"] or "")

    captured: list[str | None] = []

    async def fake_headless(prompt, **kwargs):
        captured.append(prompt)
        return 0

    monkeypatch.setattr(cli_main, "run_headless", fake_headless)
    monkeypatch.setattr("sys.stdin", io.StringIO("hello from pipe\n"))
    assert cli_main.main(["-p", "-"]) == 0
    assert captured == ["hello from pipe\n"]


async def test_rpc_metrics_rewind_restore_and_commands_args(runtime_factory, tmp_path):
    runtime = await runtime_factory(
        stream_fn=scripted_stream([("text", "ok"), ("end", "stop")])
    )
    chat = ChatController(runtime)
    services = AppServices(
        runtime=runtime,
        chat=chat,
        models=ModelManager(runtime),
        sessions=SessionManager(runtime),
    )
    commands = build_default_commands(services)
    writes: list[str] = []

    async def read_line() -> str | None:
        return None

    server = RpcServer(
        runtime=runtime,
        read_line=read_line,
        write_line=writes.append,
        chat=chat,
        models=services.models,
        sessions=services.sessions,
        commands=commands,
    )

    # 1. Default MetricsSession is wired without --metrics CLI flag.
    assert runtime._metrics is not None
    assert await server._handle_line(json.dumps({"type": "metrics", "op": "current", "id": "m1"}))
    m_cur = json.loads(writes[-1])
    assert m_cur["ok"] is True
    assert isinstance(m_cur["metrics"], dict)

    assert await server._handle_line(json.dumps({"type": "metrics", "op": "history", "id": "m2"}))
    m_hist = json.loads(writes[-1])
    assert m_hist["ok"] is True
    assert isinstance(m_hist["runs"], list)

    # 2. Rewind status/branches/clear are separated from file restore.
    runtime.rewind.checkpoint(0, "investigate auth")
    assert await server._handle_line(json.dumps({"type": "rewind", "op": "status", "id": "w1"}))
    w_st = json.loads(writes[-1])
    assert w_st["ok"] is True
    assert w_st["state"]["active"] is True
    assert w_st["state"]["goal"] == "investigate auth"

    assert await server._handle_line(json.dumps({"type": "rewind", "op": "branches", "id": "w2"}))
    w_br = json.loads(writes[-1])
    assert w_br["ok"] is True
    assert isinstance(w_br["branches"], list)

    assert await server._handle_line(json.dumps({"type": "rewind", "op": "clear", "id": "w3"}))
    w_cl = json.loads(writes[-1])
    assert w_cl["ok"] is True
    assert w_cl["cleared"] is True
    assert w_cl["state"]["active"] is False

    # 3. Restore list/apply hits SnapshotJournal separately.
    assert await server._handle_line(json.dumps({"type": "restore", "op": "list", "id": "r1"}))
    r_list = json.loads(writes[-1])
    assert r_list["ok"] is True
    assert isinstance(r_list["runs"], list)

    # 4. RPC commands catalog includes expanded slash_args hints.
    assert await server._handle_line(json.dumps({"type": "commands", "id": "c1"}))
    cmd_res = json.loads(writes[-1])
    by_name = {c["name"]: c for c in cmd_res["commands"]}
    assert "mode" in by_name and "auto" in by_name["mode"].get("args", [])
    assert "sandbox" in by_name and "workspace-write" in by_name["sandbox"].get("args", [])
    assert "goal" in by_name and "status" in by_name["goal"].get("args", [])
    assert "checkpoints" in by_name and "clear" in by_name["checkpoints"].get("args", [])

    # 5. Slash commands /metrics and /checkpoints work cleanly.
    res_m = await commands.dispatch("metrics", "")
    assert "current:" in (res_m.message or "")
    res_cp = await commands.dispatch("checkpoints", "")
    assert "active checkpoint:" in (res_cp.message or "")
    assert any(val == "switch" for val, _ in argument_values("/sessions"))
