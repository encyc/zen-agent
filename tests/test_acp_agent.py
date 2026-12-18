"""AcpAgent: the ACP method surface over the session adapter."""

import pytest
from conftest import text_stream

from zenagent.acp.jsonrpc import RpcError
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.cli.acp.agent import AcpAgent


class FakeConnection:
    def __init__(self) -> None:
        self.frames: list[dict] = []

    def notify(self, method: str, params: dict) -> None:
        self.frames.append({"method": method, "params": params})

    async def request(self, method: str, params: dict, **kwargs) -> dict:
        return {"outcome": {"outcome": "selected", "optionId": "allow_once"}}


@pytest.fixture
async def agent(app_env, tmp_path):
    async def factory(cwd, resume=None):
        return await prepare(
            RuntimeOptions(
                root=cwd,
                mode="ask",
                profile=AgentProfile(mcp=False, skills=False, templates=False),
            ),
            stream_fn=text_stream(),
            allow_missing_key=True,
        )

    instance = AcpAgent(FakeConnection(), factory)
    yield instance
    await instance.close()


async def test_initialize_advertises_only_implemented_capabilities(agent):
    result = await agent.handle_request(
        "initialize",
        {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": True}},
        },
    )
    assert result["protocolVersion"] == 1
    assert result["agentCapabilities"]["loadSession"] is True
    assert result["agentCapabilities"]["promptCapabilities"]["image"] is True
    assert result["agentCapabilities"]["mcpCapabilities"] == {
        "http": True,
        "sse": False,
    }
    assert result["agentCapabilities"]["sessionCapabilities"] == {
        "close": {},
        # Advertised because session/new now sends configOptions and
        # session/set_config_option changes them.
        "options": {},
        "list": {},
        "resume": {},
        "fork": {},
    }
    assert result["authMethods"] == []
    assert result["agentInfo"]["name"] == "zen"


async def test_new_session_rejects_relative_cwd(agent):
    with pytest.raises(RpcError) as info:
        await agent.handle_request(
            "session/new", {"cwd": "relative", "mcpServers": []}
        )
    assert info.value.code == -32602


async def test_new_session_returns_modes_and_id(agent, tmp_path):
    result = await agent.handle_request(
        "session/new", {"cwd": str(tmp_path), "mcpServers": []}
    )
    assert result["sessionId"]
    assert [m["id"] for m in result["modes"]["availableModes"]] == [
        "plan",
        "ask",
        "auto",
    ]
    assert result["modes"]["currentModeId"] == "ask"


async def test_prompt_returns_stop_reason(agent, tmp_path):
    new = await agent.handle_request(
        "session/new", {"cwd": str(tmp_path), "mcpServers": []}
    )
    result = await agent.handle_request(
        "session/prompt",
        {
            "sessionId": new["sessionId"],
            "prompt": [{"type": "text", "text": "hi"}],
        },
    )
    assert result == {"stopReason": "end_turn"}


async def test_empty_prompt_is_invalid_params(agent, tmp_path):
    new = await agent.handle_request(
        "session/new", {"cwd": str(tmp_path), "mcpServers": []}
    )
    with pytest.raises(RpcError) as info:
        await agent.handle_request(
            "session/prompt", {"sessionId": new["sessionId"], "prompt": []}
        )
    assert info.value.code == -32602


async def test_set_mode_and_close(agent, tmp_path):
    new = await agent.handle_request(
        "session/new", {"cwd": str(tmp_path), "mcpServers": []}
    )
    sid = new["sessionId"]
    assert (
        await agent.handle_request(
            "session/set_mode", {"sessionId": sid, "modeId": "plan"}
        )
        == {}
    )
    assert agent.sessions[sid].runtime.mode == "plan"
    assert await agent.handle_request("session/close", {"sessionId": sid}) == {}
    assert sid not in agent.sessions


async def test_cancel_notification_and_unknown_method(agent):
    with pytest.raises(RpcError) as info:
        await agent.handle_request("session/nope", {})
    assert info.value.code == -32601
    await agent.handle_notification("session/cancel", {"sessionId": "missing"})
