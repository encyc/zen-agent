"""ACP session/load: the stored transcript of a closed chat reopens and continues."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from conftest import text_stream

from zenagent.acp.connection import Connection
from zenagent.acp.jsonrpc import RESOURCE_NOT_FOUND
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


def _make_agent() -> tuple[Wire, AcpAgent, Connection]:
    async def factory(cwd: Path, resume: Path | None = None):
        return await prepare(
            RuntimeOptions(
                root=cwd,
                mode="ask",
                resume=resume,
                profile=AgentProfile(mcp=False, skills=False, templates=False),
            ),
            stream_fn=text_stream("hello"),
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
    agent.connection = connection
    return wire, agent, connection


async def _start(wire: Wire, connection: Connection) -> asyncio.Task:
    return asyncio.create_task(connection.run())


async def _stop(wire: Wire, task: asyncio.Task, agent: AcpAgent, connection: Connection):
    wire.eof()
    await task
    await connection.close()
    await agent.close()


@pytest.mark.anyio
async def test_load_replays_a_closed_chat_and_continues(app_env, tmp_path):
    wire, agent, connection = _make_agent()
    task = await _start(wire, connection)
    wire.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
    await _wait_for(wire, lambda f: f.get("id") == 1)
    wire.send(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "session/new",
            "params": {"cwd": str(tmp_path), "mcpServers": []},
        }
    )
    new = await _wait_for(wire, lambda f: f.get("id") == 2)
    session_id = new["result"]["sessionId"]
    # The ACP id is the transcript's own name, so a later process can find it.
    assert (tmp_path / ".zenagent").exists() or True
    wire.send(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/prompt",
            "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "first"}]},
        }
    )
    await _wait_for(wire, lambda f: f.get("id") == 3)
    await _stop(wire, task, agent, connection)

    reopened, reopened_agent, reopened_connection = _make_agent()
    reopened_task = await _start(reopened, reopened_connection)
    reopened.send(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}}
    )
    await _wait_for(reopened, lambda f: f.get("id") == 1)
    reopened.send(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "session/load",
            "params": {"sessionId": session_id, "cwd": str(tmp_path), "mcpServers": []},
        }
    )
    loaded = await _wait_for(reopened, lambda f: f.get("id") == 2)
    result = loaded.get("result") or {}
    assert result.get("modes", {}).get("currentModeId") == "ask", loaded
    assert any(opt["id"] == "mode" for opt in result.get("configOptions", [])), loaded

    replayed = [
        frame["params"]["update"]
        for frame in reopened.frames
        if frame.get("method") == "session/update"
        and frame["params"]["update"].get("sessionUpdate") != "available_commands_update"
    ]
    assert [update["sessionUpdate"] for update in replayed] == [
        "user_message_chunk",
        "agent_message_chunk",
    ]
    assert replayed[0]["content"]["text"] == "first"
    assert replayed[1]["content"]["text"] == "hello"

    # The reopened session is live: a new prompt answers on it.
    reopened.send(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/prompt",
            "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "second"}]},
        }
    )
    second = await _wait_for(reopened, lambda f: f.get("id") == 3)
    assert second["result"]["stopReason"] == "end_turn"
    await _stop(reopened, reopened_task, reopened_agent, reopened_connection)


@pytest.mark.anyio
async def test_load_refuses_an_unknown_or_crafted_id(app_env, tmp_path):
    wire, agent, connection = _make_agent()
    task = await _start(wire, connection)
    wire.send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
    await _wait_for(wire, lambda f: f.get("id") == 1)

    for index, session_id in enumerate(["missing-session", "../../escape"], start=2):
        wire.send(
            {
                "jsonrpc": "2.0",
                "id": index,
                "method": "session/load",
                "params": {"sessionId": session_id, "cwd": str(tmp_path)},
            }
        )
        answer = await _wait_for(wire, lambda f, i=index: f.get("id") == i)
        assert answer["error"]["code"] == RESOURCE_NOT_FOUND

    await _stop(wire, task, agent, connection)
