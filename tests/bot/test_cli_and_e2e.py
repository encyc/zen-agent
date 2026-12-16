"""End-to-end Phase 1 DoD integration tests for ``zen bot`` CLI and ``zenagent.bot`` exports."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from zenagent.bot import (
    ApprovalService,
    ApprovalSpec,
    BotCapabilitiesSpec,
    BotGateway,
    BotMetadata,
    BotRuntimeSpec,
    BotSlot,
    BotSpec,
    BotStore,
    ChannelBindingSpec,
    ChannelRoutingSpec,
    InteractionSpec,
    LocalControlPlane,
    MockChannelAdapter,
    StreamingSpec,
    TurnContext,
    load_bot_spec,
)
from zenagent.cli.bot_cmd import assemble_gateway
from zenagent.cli.main import main as cli_main
from zenagent.events import AgentEvent, AssistantEvent
from zenagent.types import AssistantMessage, Usage

REPO = Path(__file__).resolve().parents[2]


def _make_gateway_spec(bot_id: str = "e2e-bot", account_id: str = "mock-e2e") -> BotSpec:
    return BotSpec(
        metadata=BotMetadata(id=bot_id, name="E2E Bot"),
        runtime=BotRuntimeSpec(model="mock/offline", max_turns=4, turn_timeout_sec=30),
        capabilities=BotCapabilitiesSpec(read_only=False),
        channels=(
            ChannelBindingSpec(
                id=account_id,
                type="mock",
                transport="memory",
                routing=ChannelRoutingSpec(
                    dm_policy="open",
                    group_policy="mention_only",
                    session_scope="thread",
                ),
            ),
        ),
        interaction=InteractionSpec(
            streaming=StreamingSpec(mode="card_patch", throttle_ms=0, min_delta_chars=1),
            approval=ApprovalSpec(
                mode="ask",
                timeout_sec=30,
                approver_roles=("admin", "oncall"),
                approver_users=("u_admin",),
            ),
        ),
    )


def _text_delta(delta: str) -> AgentEvent:
    return AgentEvent(
        type="message_update",
        assistant_event=AssistantEvent(
            type="text_delta",
            partial=AssistantMessage(
                content=[],
                provider="mock",
                model="mock/offline",
                usage=Usage(),
                stop_reason="stop",
                timestamp=0,
            ),
            delta=delta,
        ),
    )


def test_bot_package_exports_have_no_optional_dependency_imports() -> None:
    """Importing ``zenagent.bot`` exposes all public symbols without pulling optional SDKs."""
    code = (
        "import sys, zenagent.bot as bot\n"
        "missing = [n for n in bot.__all__ if not hasattr(bot, n)]\n"
        "assert not missing, f'missing exports: {missing}'\n"
        "for opt in ('lark_oapi', 'dingtalk_stream', 'yaml', 'aiohttp'):\n"
        "    assert opt not in sys.modules, f'optional dep imported eagerly: {opt}'\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr


def test_cli_bot_init_generates_valid_spec_and_guards_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)

    rc = cli_main(["bot", "init", "--id", "ops-helper", "--name", "值班助手", "--channel", "feishu"])
    assert rc == 0
    out = capsys.readouterr().out
    yaml_path = tmp_path / ".zenagent" / "bots" / "ops-helper.yaml"
    assert yaml_path.is_file()
    assert "FEISHU_BOT_CREDENTIALS" in out

    yaml_text = yaml_path.read_text(encoding="utf-8")
    assert "apiVersion: zenbot/v1" in yaml_text
    assert "kind: BotSpec" in yaml_text
    assert "id: ops-helper" in yaml_text
    assert 'credentials_ref: "env:FEISHU_BOT_CREDENTIALS"' in yaml_text
    if importlib.util.find_spec("yaml") is not None:
        loaded_yaml = load_bot_spec(yaml_path)
        assert loaded_yaml.metadata.id == "ops-helper"
        assert loaded_yaml.channels[0].type == "feishu"

    # Second call without --force must refuse to overwrite
    rc_dup = cli_main(["bot", "init", "--id", "ops-helper"])
    assert rc_dup == 1
    assert "already exists" in capsys.readouterr().err

    # With --force and JSON output path, load_bot_spec always validates even without PyYAML
    json_path = tmp_path / "dingtalk-bot.json"
    rc_json = cli_main(
        [
            "bot",
            "init",
            "--id",
            "dt-ops",
            "--name",
            "钉钉助手",
            "--channel",
            "dingtalk",
            "--output",
            str(json_path),
            "--force",
        ]
    )
    assert rc_json == 0
    loaded_json = load_bot_spec(json_path)
    assert loaded_json.metadata.id == "dt-ops"
    assert loaded_json.metadata.name == "钉钉助手"
    assert loaded_json.channels[0].type == "dingtalk"
    assert loaded_json.channels[0].credentials_ref == "env:DINGTALK_BOT_CREDENTIALS"

    # Invalid id rejected
    assert cli_main(["bot", "init", "--id", "bad id!"]) == 2


def test_cli_bot_test_mock_streaming_429_and_approval(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Phase 1 DoD: offline mock drill covers streaming, 429 degradation, and HITL approval."""
    rc = cli_main(
        [
            "bot",
            "test",
            "--channel",
            "mock",
            "--simulate-429",
            "3",
            "--with-approval",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["streaming"]["final_status"] == "done"
    assert payload["streaming"]["card_updates"] >= 1
    assert payload["rate_limit"]["simulated_429"] == 3
    assert payload["rate_limit"]["degraded"] is True
    assert payload["rate_limit"]["ok"] is True
    assert payload["approval"]["non_admin_rejected"] is True
    assert payload["approval"]["admin_approved"] is True
    assert payload["approval"]["tool_decision"] == "allow"

    # Also verify plain-text output + custom --config file
    cfg_path = tmp_path / "custom-bot.json"
    assert cli_main(["bot", "init", "--id", "custom-bot", "--channel", "mock", "--output", str(cfg_path)]) == 0
    capsys.readouterr()

    rc_text = cli_main(["bot", "test", "--channel", "mock", "--config", str(cfg_path)])
    assert rc_text == 0
    text_out = capsys.readouterr().out
    assert "[PASS]" in text_out
    assert "custom-bot" in text_out


async def test_cli_status_approve_and_logs_e2e_with_live_gateway(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """End-to-end linkage between CLI commands and live BotGateway + LocalControlPlane."""
    data_dir = tmp_path / "botdata"
    sock_dir = tempfile.TemporaryDirectory(dir="/tmp", prefix="zb-")
    socket_path = Path(sock_dir.name) / "c.sock"
    spec = _make_gateway_spec()
    store = BotStore(data_dir / "gateway.db")
    approvals = ApprovalService(store)
    adapter = MockChannelAdapter(account_id="mock-e2e", channel_type="mock")

    approval_started = asyncio.Event()
    turn_done = asyncio.Event()
    observed: dict[str, str] = {}

    async def _slot_factory(s: BotSpec, session_key: str, session_path: Path) -> BotSlot:
        return BotSlot(
            key=session_key,
            root=tmp_path,
            project_key=f"{s.metadata.tenant_id}:{s.metadata.project_id}",
            session_path=str(session_path),
            bot_id=s.metadata.id,
        )

    async def _turn_runner(ctx: TurnContext) -> None:
        observed["trace_id"] = ctx.trace_id
        await ctx.emit(_text_delta("开始执行敏感操作..."))
        approval_started.set()
        decision = await ctx.confirm_callback(
            "bash",
            {"command": "deploy --env prod"},
            SimpleNamespace(risk="high"),
        )
        observed["decision"] = decision
        await ctx.emit(_text_delta(f"\n审批结果：{decision}"))
        await ctx.emit(AgentEvent(type="agent_end", termination="stop", turns=1))
        turn_done.set()

    gateway_ref: list[BotGateway] = []

    async def _status_provider() -> dict:
        return await gateway_ref[0].status()

    control_plane = LocalControlPlane(
        approvals,
        socket_path=socket_path,
        status_provider=_status_provider,
    )
    gateway = BotGateway(
        [spec],
        store=store,
        data_dir=data_dir,
        approval_service=approvals,
        control_plane=control_plane,
        slot_factory=_slot_factory,
        turn_runner=_turn_runner,
    )
    gateway_ref.append(gateway)
    gateway.register_adapter(adapter)
    await gateway.start()

    try:
        # Inject group @mention inbound message to trigger pending approval
        await adapter.inject_message(
            "@e2e-bot 发布生产版本",
            sender_uid="u_dev",
            sender_name="Dev",
            chat_id="oc_group_1",
            chat_type="group",
            mentions=["e2e-bot"],
        )
        await asyncio.wait_for(approval_started.wait(), timeout=5.0)

        # Wait until ticket is persisted in SQLite
        ticket_id = ""
        for _ in range(100):
            pending = store.list_tickets(state="pending")
            if pending:
                ticket_id = pending[0].ticket_id
                break
            await asyncio.sleep(0.01)
        assert ticket_id

        # 1. `zen bot status --socket ... --json`
        capsys.readouterr()
        rc_status = await asyncio.to_thread(
            cli_main,
            ["bot", "status", "--socket", str(socket_path), "--json"],
        )
        assert rc_status == 0
        status_data = json.loads(capsys.readouterr().out)
        assert status_data["running"] is True
        assert "e2e-bot" in status_data["bots"]
        assert status_data["adapters"]["mock-e2e"]["status"] == "healthy"
        assert status_data["active_slots"] >= 1
        assert any(t["ticket_id"] == ticket_id for t in status_data["tickets"])

        # 2. `zen bot approve <ticket_id> --decision allow` wakes suspended turn immediately
        rc_approve = await asyncio.to_thread(
            cli_main,
            [
                "bot",
                "approve",
                ticket_id,
                "--decision",
                "allow",
                "--actor",
                "u_cli_admin",
                "--socket",
                str(socket_path),
                "--json",
            ],
        )
        assert rc_approve == 0
        approve_data = json.loads(capsys.readouterr().out)
        assert approve_data["ok"] is True
        assert approve_data["ticket"]["state"] == "approved"
        assert approve_data["ticket"]["decided_by"] == "u_cli_admin"

        await asyncio.wait_for(turn_done.wait(), timeout=5.0)
        assert observed["decision"] == "allow"

        # Let _execute_turn write turn.completed audit log
        for _ in range(50):
            entries = store.query_audit_logs(trace_id=observed["trace_id"])
            if any(e.event_type == "turn.completed" for e in entries):
                break
            await asyncio.sleep(0.01)

        # 3. `zen bot logs --trace <id>` via live control plane
        rc_logs_live = await asyncio.to_thread(
            cli_main,
            [
                "bot",
                "logs",
                "--trace",
                observed["trace_id"],
                "--socket",
                str(socket_path),
                "--json",
            ],
        )
        assert rc_logs_live == 0
        logs_live = json.loads(capsys.readouterr().out)
        assert logs_live["source"] == "control_plane"
        event_types = {row["event_type"] for row in logs_live["logs"]}
        assert {"turn.started", "approval.requested", "approval.decided", "turn.completed"} <= event_types
    finally:
        await gateway.stop(grace_sec=2.0)
        store.close()
        sock_dir.cleanup()

    # 4. Offline fallback: `zen bot status` reports offline; `zen bot logs` falls back to SQLite
    rc_offline = await asyncio.to_thread(
        cli_main,
        ["bot", "status", "--socket", str(socket_path), "--json"],
    )
    assert rc_offline == 1
    offline_payload = json.loads(capsys.readouterr().out)
    assert offline_payload["running"] is False

    rc_logs_sqlite = await asyncio.to_thread(
        cli_main,
        [
            "bot",
            "logs",
            "--trace",
            observed["trace_id"],
            "--socket",
            str(socket_path),
            "--db",
            str(data_dir / "gateway.db"),
            "--json",
        ],
    )
    assert rc_logs_sqlite == 0
    logs_sqlite = json.loads(capsys.readouterr().out)
    assert logs_sqlite["source"] == "sqlite"
    assert len(logs_sqlite["logs"]) >= 4


@pytest.mark.parametrize(
    ("cli_decision", "expected_state"),
    [
        ("always", "approved_session"),
        ("deny", "denied"),
    ],
)
async def test_cli_approve_decision_mapping(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    cli_decision: str,
    expected_state: str,
) -> None:
    """Verify CLI ``--decision always|deny`` maps to ``approved_session|denied``."""
    store = BotStore(tmp_path / "gateway.db")
    approvals = ApprovalService(store)
    sock_dir = tempfile.TemporaryDirectory(dir="/tmp", prefix="zba-")
    socket_path = Path(sock_dir.name) / "c.sock"
    cp = LocalControlPlane(approvals, socket_path=socket_path)
    await cp.start()
    try:
        ticket = store.create_ticket(
            trace_id="trace_map_1",
            session_key="default:default:bot:mock:chat:1",
            bot_id="bot",
            request_id="req_map_1",
            tool_name="bash",
            args_preview='{"cmd":"ls"}',
            risk_level="high",
            allowed_approvers={"roles": ["admin"], "users": ["u_admin"]},
            channel_target={"channel_id": "mock", "chat_id": "1"},
            ttl_sec=60,
        )
        rc = await asyncio.to_thread(
            cli_main,
            [
                "bot",
                "approve",
                ticket.ticket_id,
                "--decision",
                cli_decision,
                "--actor",
                "u_admin",
                "--socket",
                str(socket_path),
                "--json",
            ],
        )
        assert rc == 0
        resp = json.loads(capsys.readouterr().out)
        assert resp["ok"] is True
        assert resp["ticket"]["state"] == expected_state
    finally:
        await cp.stop()
        store.close()
        sock_dir.cleanup()


def test_assemble_gateway_wires_adapters_and_watcher(tmp_path: Path) -> None:
    cfg = tmp_path / "bot.json"
    assert cli_main(["bot", "init", "--id", "wired-bot", "--channel", "mock", "--output", str(cfg)]) == 0
    spec = load_bot_spec(cfg)
    gw, store, cp = assemble_gateway(
        [spec],
        data_dir=tmp_path / "gw-data",
        watch_target=tmp_path,
    )
    try:
        assert "mock-main" in gw.adapters
        assert cp.socket_path == tmp_path / "gw-data" / "control.sock"
        assert gw.router.get_bot("wired-bot") is not None
    finally:
        store.close()
