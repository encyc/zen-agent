"""MCP connections no longer gate the boot (or a prompt, beyond a grace).

A server that spawns ``npx``/``ssh`` or answers over the network used to be
awaited inside :func:`prepare`, so the window waited on it and every request
queued behind it. These cases pin the new contract: the boot returns with the
manager in hand, the tools compose when the connections land, and one prompt
waits — bounded — so a run never starts on the partial list.
"""

from __future__ import annotations

import asyncio

from conftest import text_stream

from zenagent.app import chat as chat_module
from zenagent.app.chat import ChatController
from zenagent.app.runtime.core import Runtime


class SlowManager:
    """An MCP manager whose connections hang until released."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.started = False
        self.closed = False
        self.warnings: list[str] | None = ["slow: did not answer"]

    def tool_defs(self) -> list:
        return []

    @property
    def connected_names(self) -> list[str]:
        return []

    async def start(self) -> list[str]:
        await self.gate.wait()
        self.started = True
        return list(self.warnings or [])

    async def close(self) -> None:
        self.closed = True


def recording_recompose(runtime: Runtime) -> list[int]:
    calls: list[int] = []
    original = runtime._recompose

    def spy() -> None:
        calls.append(1)
        original()

    runtime._recompose = spy  # type: ignore[method-assign]
    return calls


async def test_connections_land_behind_the_boot_and_compose_later(runtime_factory):
    runtime = await runtime_factory()
    manager = SlowManager()
    calls = recording_recompose(runtime)

    runtime.mcp = manager
    runtime.begin_mcp_start(manager)

    # The boot is already over: the connection is still in flight.
    assert manager.started is False
    assert await runtime.wait_mcp(0.01) is False
    assert calls == []

    manager.gate.set()
    await runtime.wait_mcp(1.0)
    assert calls, "the tools must be composed once the connections land"
    assert any("did not answer" in warning for warning in runtime.warnings)
    # Applied exactly once: a second join must not rebuild the tool list.
    assert runtime.apply_mcp_tools() is False
    assert len(calls) == 1


async def test_a_wedged_server_costs_one_prompt_a_bounded_wait(
    runtime_factory, monkeypatch
):
    manager = SlowManager()
    seen: list[bool] = []

    async def stream(model, messages, tools, options):
        seen.append(manager.started)
        async for event in text_stream("ok")(model, messages, tools, options):
            yield event

    runtime = await runtime_factory(stream_fn=stream)
    runtime.mcp = manager
    runtime.begin_mcp_start(manager)
    monkeypatch.setattr(chat_module, "MCP_PROMPT_GRACE_S", 0.05)

    chat = ChatController(runtime, on_change=lambda: None)
    await chat.submit("hi")
    assert chat._task is not None
    await asyncio.wait_for(chat._task, timeout=5)

    # The run went ahead without the tools rather than hanging on them.
    assert seen == [False]


async def test_a_prompt_waits_for_a_connection_that_is_still_landing(
    runtime_factory, monkeypatch
):
    manager = SlowManager()
    seen: list[bool] = []

    async def stream(model, messages, tools, options):
        seen.append(manager.started)
        async for event in text_stream("ok")(model, messages, tools, options):
            yield event

    runtime = await runtime_factory(stream_fn=stream)
    runtime.mcp = manager
    runtime.begin_mcp_start(manager)
    monkeypatch.setattr(chat_module, "MCP_PROMPT_GRACE_S", 2.0)

    chat = ChatController(runtime, on_change=lambda: None)
    await chat.submit("hi")
    assert chat._task is not None
    await asyncio.sleep(0.05)
    assert seen == [], "the model must not be called while the tools are landing"
    manager.gate.set()
    await asyncio.wait_for(chat._task, timeout=5)

    assert seen == [True], "the first prompt sees the tools that landed"


async def test_closing_a_runtime_abandons_the_connection(runtime_factory):
    runtime = await runtime_factory()
    manager = SlowManager()
    runtime.mcp = manager
    runtime.begin_mcp_start(manager)

    await asyncio.wait_for(runtime.close(), timeout=5)

    assert runtime._mcp_task is None
    assert manager.closed is True
