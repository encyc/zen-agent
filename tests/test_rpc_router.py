"""Task-6: router RPC ops, in-process Bot reload, and the TUI /router command."""

from __future__ import annotations

from pathlib import Path

import pytest

from zenagent.app.runtime.core import Runtime
from zenagent.app.runtime.provider_reload import (
    apply_pending_provider_rebind,
    is_pending_provider_rebind,
)
from zenagent.app.runtime.types import RuntimeOptions
from zenagent.cli.rpc.ops_providers import dispatch_providers_op
from zenagent.cli.rpc.server import RpcServer


class _Frames(list):
    pass


def _make_server(rt: Runtime) -> RpcServer:
    async def _noop_read():
        return None

    server = RpcServer(
        rt.agent,
        read_line=_noop_read,
        write_line=lambda line: None,
        runtime=rt,
    )
    return server


async def _call(server: RpcServer, frames: list, payload: dict) -> dict:
    await dispatch_providers_op(server, payload, "req-1")
    assert frames
    return frames[-1]


@pytest.fixture
def cfg_path(tmp_path: Path, monkeypatch) -> Path:
    cfg = tmp_path / "config.toml"
    monkeypatch.setattr("zenagent.config.config_path", lambda: cfg)
    monkeypatch.setattr("zenagent.cli.rpc.ops_providers.global_config_path", lambda: cfg)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    return cfg


async def _bootstrap(tmp_path: Path, monkeypatch) -> Runtime:
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    return await Runtime.bootstrap(
        RuntimeOptions(root=tmp_path), allow_missing_key=True
    )


@pytest.mark.asyncio
async def test_rpc_router_get_returns_current_config(
    tmp_path: Path, monkeypatch, cfg_path: Path
):
    rt = await _bootstrap(tmp_path, monkeypatch)
    try:
        server = _make_server(rt)
        frames: list[dict] = []
        server._send = frames.append  # type: ignore[method-assign]
        res = await _call(server, frames, {"type": "providers", "op": "router_get"})
        assert res["ok"] is True
        assert res["router"] == {
            "enabled": False,
            "fast": "",
            "balanced": "",
            "strong": "",
        }
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_rpc_router_save_persists_and_reloads_coding_and_bot_slots(
    tmp_path: Path, monkeypatch, cfg_path: Path
):
    rt = await _bootstrap(tmp_path, monkeypatch)
    try:
        server = _make_server(rt)
        frames: list[dict] = []
        server._send = frames.append  # type: ignore[method-assign]

        # register a live fake bot slot that must get reloaded too
        reloaded: list[str] = []

        class _FakeSlot:
            def __init__(self) -> None:
                self.runtime = rt

        class _FakeHost:
            def __init__(self) -> None:
                self.slots = {"s1": _FakeSlot()}
                self.called = 0

            def reload_providers(self) -> bool:
                self.called += 1
                reloaded.append("bot")
                return False

        host = _FakeHost()
        res = await _call_and_dispatch(
            server,
            frames,
            {
                "type": "providers",
                "op": "router_save",
                "enabled": True,
                "fast": "deepseek/deepseek-flash",
                "balanced": "",
                "strong": "",
            },
            host,
        )
        assert res["ok"] is True, res
        assert res["router"]["enabled"] is True
        assert res["router"]["fast"] == "deepseek/deepseek-flash"
        assert res["apply_pending"] is False
        assert host.called == 1
        assert rt.user_config.router.enabled is True
        assert rt.user_config.router.fast == "deepseek/deepseek-flash"
        text = cfg_path.read_text(encoding="utf-8")
        assert "[router]" in text and "deepseek/deepseek-flash" in text
        # system prompt now carries the router guidance
        assert "tier=" in rt.agent.system_prompt
    finally:
        await rt.close()


async def _call_and_dispatch(server, frames, payload, host=None):
    await dispatch_providers_op(server, payload, "req-2", host=host)
    assert frames
    return frames[-1]


@pytest.mark.asyncio
async def test_rpc_router_save_rejects_project_layer_custom_provider(
    tmp_path: Path, monkeypatch, cfg_path: Path
):
    # A project-local config defines a custom provider that must be invisible
    # to global router validation.
    project_dir = tmp_path / "proj"
    (project_dir / ".zenagent").mkdir(parents=True)
    (project_dir / ".zenagent" / "config.toml").write_text(
        """
[providers.custom.local]
base_url = "http://127.0.0.1:8080/v1"
api_key_env = "LOCAL_KEY"
adapter = "openai-completions"

[[providers.custom.local.models]]
id = "proj-only"
context_window = 1000
max_tokens = 100
reasoning = false
""",
        encoding="utf-8",
    )
    monkeypatch.chdir(project_dir)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    rt = await Runtime.bootstrap(
        RuntimeOptions(root=project_dir), allow_missing_key=True
    )
    try:
        server = _make_server(rt)
        frames: list[dict] = []
        server._send = frames.append  # type: ignore[method-assign]
        res = await _call(
            server,
            frames,
            {
                "type": "providers",
                "op": "router_save",
                "enabled": True,
                "fast": "local/proj-only",
                "balanced": "",
                "strong": "",
            },
        )
        assert res["type"] == "error"
        assert "local" in res["message"]
        assert not cfg_path.exists()
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_rpc_router_save_allows_disabling_with_stale_model_and_allows_missing_key(
    tmp_path: Path, monkeypatch, cfg_path: Path
):
    # Stale model in config while enabled would block; disabling must succeed.
    cfg_path.write_text(
        '[router]\nenabled = true\nfast = "gone/old-model"\n', encoding="utf-8"
    )
    rt = await _bootstrap(tmp_path, monkeypatch)
    try:
        server = _make_server(rt)
        frames: list[dict] = []
        server._send = frames.append  # type: ignore[method-assign]
        # enabled=False with a removed model must persist fine
        res = await _call(
            server,
            frames,
            {
                "type": "providers",
                "op": "router_save",
                "enabled": False,
                "fast": "gone/old-model",
                "balanced": "",
                "strong": "",
            },
        )
        assert res["ok"] is True, res
        assert res["router"]["enabled"] is False
        # enabled=True with a real catalog model but no API key must persist
        monkeypatch.setattr(
            "zenagent.cli.rpc.ops_providers.api_key_for",
            lambda catalog, model: None,
            raising=False,
        )
        res2 = await _call(
            server,
            frames,
            {
                "type": "providers",
                "op": "router_save",
                "enabled": True,
                "fast": "deepseek/deepseek-flash",
                "balanced": "",
                "strong": "",
            },
        )
        assert res2["ok"] is True, res2
        assert res2["router"]["fast"] == "deepseek/deepseek-flash"
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_rpc_router_save_reports_apply_pending_when_slot_streaming(
    tmp_path: Path, monkeypatch, cfg_path: Path
):
    rt = await _bootstrap(tmp_path, monkeypatch)
    try:
        server = _make_server(rt)
        frames: list[dict] = []
        server._send = frames.append  # type: ignore[method-assign]
        monkeypatch.setattr(
            type(rt.agent), "is_streaming", property(lambda self: True)
        )
        res = await _call(
            server,
            frames,
            {
                "type": "providers",
                "op": "router_save",
                "enabled": True,
                "fast": "deepseek/deepseek-flash",
                "balanced": "",
                "strong": "",
            },
        )
        assert res["ok"] is True, res
        assert res["apply_pending"] is True
        assert is_pending_provider_rebind(rt) is True
        # in-flight prompt untouched
        assert "tier=" not in rt.agent.system_prompt
        monkeypatch.setattr(
            type(rt.agent), "is_streaming", property(lambda self: False)
        )
        apply_pending_provider_rebind(rt)
        assert is_pending_provider_rebind(rt) is False
        assert "tier=" in rt.agent.system_prompt
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_tui_router_command_status_and_toggle(
    tmp_path: Path, monkeypatch, cfg_path: Path
):
    from zenagent.app.chat import ChatController
    from zenagent.app.commands.registry import AppServices, build_default_commands
    from zenagent.app.models import ModelManager
    from zenagent.app.sessions.manager import SessionManager

    rt = await _bootstrap(tmp_path, monkeypatch)
    try:
        chat = ChatController(rt)
        services = AppServices(
            runtime=rt,
            chat=chat,
            models=ModelManager(rt),
            sessions=SessionManager(rt),
        )
        registry = build_default_commands(services)
        assert registry.get("router") is not None

        out = await registry.dispatch("router", "")
        assert "off" in out.message.lower()

        on = await registry.dispatch("router", "on")
        assert "on" in on.message.lower()
        assert rt.user_config.router.enabled is True

        status = await registry.dispatch("router", "")
        assert "on" in status.message.lower()

        off = await registry.dispatch("router", "off")
        assert rt.user_config.router.enabled is False
        assert "off" in off.message.lower()
    finally:
        await rt.close()


@pytest.mark.asyncio
async def test_registry_op_provider_and_wire_fresh():
    from zenagent.cli.rpc.protocol import validate_registry

    assert validate_registry() == []


@pytest.mark.asyncio
async def test_tui_router_status_flags_missing_key_and_unknown_model(
    tmp_path: Path, monkeypatch, cfg_path: Path
):
    from zenagent.app.chat import ChatController
    from zenagent.app.commands.registry import AppServices, build_default_commands
    from zenagent.app.models import ModelManager
    from zenagent.app.sessions.manager import SessionManager

    cfg_path.write_text(
        '[router]\nenabled = true\nfast = "deepseek/deepseek-flash"\n'
        'balanced = "ghost/removed"\nstrong = ""\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "zenagent.settings.get_api_key",
        lambda name: None,
    )
    rt = await _bootstrap(tmp_path, monkeypatch)
    try:
        chat = ChatController(rt)
        services = AppServices(
            runtime=rt,
            chat=chat,
            models=ModelManager(rt),
            sessions=SessionManager(rt),
        )
        registry = build_default_commands(services)
        out = await registry.dispatch("router", "")
        msg = out.message
        # missing API key flagged inline like the Desktop warning
        fast_line = next(line for line in msg.splitlines() if "fast:" in line)
        assert "missing key" in fast_line
        # unknown model flagged as not in catalog
        balanced_line = next(line for line in msg.splitlines() if "balanced:" in line)
        assert "not in catalog" in balanced_line
        strong_line = next(line for line in msg.splitlines() if "strong:" in line)
        assert "unconfigured" in strong_line
    finally:
        await rt.close()
