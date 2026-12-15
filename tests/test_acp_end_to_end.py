"""Full ACP wire path: initialize → session/new → prompt → permission → result."""

from __future__ import annotations

import asyncio
import json

import pytest
from conftest import scripted_stream

from zenagent.acp.connection import Connection
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.cli.acp.agent import AcpAgent


class Wire:
    def __init__(self) -> None:
        self.lines: asyncio.Queue[str | None] = asyncio.Queue()
        self.frames: list[dict] = []

    async def read(self) -> str | None:
        return await self.lines.get()

    def write(self, line: str) -> None:
        self.frames.append(json.loads(line))

    def send(self, message: dict) -> None:
        self.lines.put_nowait(json.dumps(message))

    def eof(self) -> None:
        self.lines.put_nowait(None)


async def _wait_for(wire: Wire, predicate, timeout: float = 10.0) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        for frame in wire.frames:
            if predicate(frame):
                return frame
        await asyncio.sleep(0.01)
    raise AssertionError("expected wire frame never arrived")


@pytest.fixture
async def wire_agent(app_env, tmp_path):
    async def factory(cwd, resume=None):
        return await prepare(
            RuntimeOptions(
                root=cwd,
                mode="ask",
                profile=AgentProfile(mcp=False, skills=False, templates=False),
            ),
            stream_fn=scripted_stream(
                [
                    (
                        "tool",
                        ("call-1", "write_file", {"path": "a.txt", "content": "hi"}),
                    ),
                    ("end", "tool_use"),
                ],
                [("text", "done"), ("end", "stop")],
            ),
            allow_missing_key=True,
        )

    wire = Wire()
    agent = AcpAgent(wire, factory)
    connection = Connection(
        wire.read,
        wire.write,
        on_request=agent.handle_request,
        on_notification=agent.handle_notification,
    )
    # The session announces updates and asks permissions through the real
    # connection, not the raw pipe.
    agent.connection = connection
    task = asyncio.create_task(connection.run())
    yield wire, agent, connection, tmp_path
    wire.eof()
    await task
    await connection.close()
    await agent.close()


async def test_full_prompt_with_permission(wire_agent):
    wire, _agent, _connection, tmp_path = wire_agent
    wire.send(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": 1, "clientCapabilities": {}},
        }
    )
    init = await _wait_for(wire, lambda frame: frame.get("id") == 1)
    assert init["result"]["agentCapabilities"]["loadSession"] is True

    wire.send(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "session/new",
            "params": {"cwd": str(tmp_path), "mcpServers": []},
        }
    )
    new = await _wait_for(wire, lambda frame: frame.get("id") == 2)
    session_id = new["result"]["sessionId"]

    wire.send(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/prompt",
            "params": {
                "sessionId": session_id,
                "prompt": [{"type": "text", "text": "write it"}],
            },
        }
    )

    permission = await _wait_for(
        wire, lambda frame: frame.get("method") == "session/request_permission"
    )
    assert permission["params"]["toolCall"]["toolCallId"] == "call-1"
    wire.send(
        {
            "jsonrpc": "2.0",
            "id": permission["id"],
            "result": {"outcome": {"outcome": "selected", "optionId": "allow_once"}},
        }
    )

    result = await _wait_for(wire, lambda frame: frame.get("id") == 3)
    assert result["result"] == {"stopReason": "end_turn"}
    assert (tmp_path / "a.txt").read_text() == "hi"
    updates = [
        frame["params"]["update"]
        for frame in wire.frames
        if frame.get("method") == "session/update"
    ]
    assert any(update["sessionUpdate"] == "agent_message_chunk" for update in updates)
    assert any(update["sessionUpdate"] == "tool_call" for update in updates)
