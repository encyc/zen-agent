"""A /compact must not hold the RPC read loop.

The summarizer streams for tens of seconds on a large transcript. While it ran
inline, every other request — the desktop's status poll, a transcript read, a
session switch — sat unread in the pipe, so the whole app looked frozen for the
duration of the summary. These tests pin the two properties that fix relies on:
other requests are answered mid-compaction, and Esc (``cancel``) stops it.
"""

import asyncio
import json

from zenagent.agent.session import Session
from zenagent.app.chat import ChatController
from zenagent.app.commands.registry import AppServices, build_default_commands
from zenagent.app.models import ModelManager
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.app.sessions.manager import SessionManager
from zenagent.cli.rpc.server import RpcServer
from zenagent.events import Aborted, AssistantEvent
from zenagent.i18n import t
from zenagent.types import AssistantMessage, TextContent, Usage, UserMessage


def gated_stream(entered: asyncio.Event, gate: asyncio.Event):
    """A summarizer that blocks until ``gate`` (or an abort) releases it."""

    async def stream(model, messages, tools, options):
        entered.set()
        abort = options.abort
        waiters = [asyncio.create_task(gate.wait())]
        if abort is not None:
            waiters.append(asyncio.create_task(abort.wait()))
        _done, pending = await asyncio.wait(
            waiters, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        if abort is not None and abort.aborted:
            raise Aborted("aborted")
        partial = AssistantMessage(
            content=[TextContent(text="摘要正文")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="stop",
            timestamp=0,
        )
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


async def build(runtime_factory, *, stream_fn):
    runtime = await runtime_factory(stream_fn=stream_fn)
    runtime.agent.replace_messages(
        [
            UserMessage(content="问" * 200, timestamp=1),
            AssistantMessage(
                content=[TextContent(text="答" * 200)],
                provider="p",
                model="m",
                usage=Usage(),
                stop_reason="stop",
                timestamp=2,
            ),
        ]
    )
    chat = ChatController(runtime)
    services = AppServices(
        runtime=runtime,
        chat=chat,
        models=ModelManager(runtime),
        sessions=SessionManager(runtime),
    )
    queue: asyncio.Queue[str | None] = asyncio.Queue()
    frames: list[dict] = []

    def write_line(line: str) -> None:
        frames.append(json.loads(line))

    server = RpcServer(
        runtime=runtime,
        read_line=queue.get,
        write_line=write_line,
        chat=chat,
        models=services.models,
        sessions=services.sessions,
        commands=build_default_commands(services),
    )
    return runtime, server, queue, frames


async def wait_for(frames: list[dict], request_id: str, *, timeout: float = 2.0) -> dict:
    """Wait for the frame answering ``request_id``; fail the test on timeout."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        for frame in frames:
            if frame.get("id") == request_id:
                return frame
        await asyncio.sleep(0.01)
    raise AssertionError(f"no answer for {request_id!r} within {timeout}s")


async def test_status_is_answered_while_a_compaction_streams(runtime_factory):
    entered, gate = asyncio.Event(), asyncio.Event()
    runtime, server, queue, frames = await build(
        runtime_factory, stream_fn=gated_stream(entered, gate)
    )
    running = asyncio.create_task(server.run())
    try:
        await queue.put(json.dumps({"type": "command", "name": "compact", "id": "c"}))
        await asyncio.wait_for(entered.wait(), timeout=2)

        # The loop is free: a status request sent mid-summary answers at once.
        await queue.put(json.dumps({"type": "status", "id": "s"}))
        status = await wait_for(frames, "s", timeout=1.0)
        assert status["ok"] is True
        # ...and it reports the compaction, so a frontend can show a stop
        # affordance instead of a dead window.
        assert status["running"] is True
        assert status["compacting"] is True
        assert all(frame.get("id") != "c" for frame in frames), "compact answered early"

        gate.set()
        compacted = await wait_for(frames, "c", timeout=2.0)
        assert compacted["ok"] is True
        assert compacted["reset_transcript"] is True
        assert compacted["message"]
    finally:
        gate.set()
        await queue.put(None)
        await running
        await runtime.close()


async def test_cancel_stops_a_compaction_and_writes_nothing(runtime_factory):
    entered, gate = asyncio.Event(), asyncio.Event()
    runtime, server, queue, frames = await build(
        runtime_factory, stream_fn=gated_stream(entered, gate)
    )
    running = asyncio.create_task(server.run())
    try:
        await queue.put(json.dumps({"type": "command", "name": "compact", "id": "c"}))
        await asyncio.wait_for(entered.wait(), timeout=2)

        await queue.put(json.dumps({"type": "cancel", "id": "x"}))
        cancelled = await wait_for(frames, "x", timeout=1.0)
        assert cancelled["cancelled"] is True

        answered = await wait_for(frames, "c", timeout=2.0)
        assert answered["message"] == t("notice.compaction_cancelled")
        # Once it is cancelled the agent is no longer compacting: the status
        # the frontend reads must settle back to false.
        await queue.put(json.dumps({"type": "status", "id": "s2"}))
        settled = await wait_for(frames, "s2", timeout=1.0)
        assert settled["compacting"] is False
        # Cancelled means nothing was appended: no boundary in the session.
        path = runtime.session.path
        written = path.read_text(encoding="utf-8") if path.exists() else ""
        assert '"type": "compaction"' not in written
    finally:
        gate.set()
        await queue.put(None)
        await running
        await runtime.close()


async def test_a_second_compact_is_refused_while_one_runs(runtime_factory):
    entered, gate = asyncio.Event(), asyncio.Event()
    runtime, server, queue, frames = await build(
        runtime_factory, stream_fn=gated_stream(entered, gate)
    )
    running = asyncio.create_task(server.run())
    try:
        await queue.put(json.dumps({"type": "command", "name": "compact", "id": "c1"}))
        await asyncio.wait_for(entered.wait(), timeout=2)
        await queue.put(json.dumps({"type": "command", "name": "compact", "id": "c2"}))
        refused = await wait_for(frames, "c2", timeout=1.0)
        assert refused["type"] == "error"
        assert "already running" in refused["message"]

        gate.set()
        await wait_for(frames, "c1", timeout=2.0)
    finally:
        gate.set()
        await queue.put(None)
        await running
        await runtime.close()


async def test_a_prompt_is_refused_while_a_compaction_streams(runtime_factory):
    entered, gate = asyncio.Event(), asyncio.Event()
    runtime, server, queue, frames = await build(
        runtime_factory, stream_fn=gated_stream(entered, gate)
    )
    running = asyncio.create_task(server.run())
    try:
        await queue.put(json.dumps({"type": "command", "name": "compact", "id": "c"}))
        await asyncio.wait_for(entered.wait(), timeout=2)
        await queue.put(json.dumps({"type": "prompt", "text": "hi", "id": "p"}))
        refused = await wait_for(frames, "p", timeout=1.0)
        assert refused["type"] == "error"
        assert refused["message"] == "busy"

        gate.set()
        await wait_for(frames, "c", timeout=2.0)
    finally:
        gate.set()
        await queue.put(None)
        await running
        await runtime.close()


async def test_a_compaction_in_one_session_does_not_block_viewing_another(
    tmp_path, monkeypatch, runtime_factory
):
    """The desktop runs every session through one `zen rpc` pipe.

    So "compact this conversation" and "switch to that one" are two requests
    on the same stdin. If the host awaits the summary, the switch is not even
    read — which is why the two looked related. This pins the other behaviour:
    a transcript request for a session no slot holds is answered from disk
    while the first session is still summarizing.
    """
    from zenagent.app.permissions import PermissionBroker
    from zenagent.app.runtime.bootstrap import PreparedFrontend
    from zenagent.cli.rpc.host import RpcHost
    from zenagent.cli.rpc.slot import RuntimeSlot

    alpha = tmp_path / "alpha"
    beta = tmp_path / "beta"
    for root in (alpha, beta):
        (root / ".git").mkdir(parents=True)

    from zenagent import project as project_paths

    # A real session file for the session being *viewed*, so the host can
    # answer without a slot (the desktop's click path).
    sessions_dir = project_paths.project_sessions_dir(root=beta)
    sessions_dir.mkdir(parents=True, exist_ok=True)
    other = Session(sessions_dir / "other.jsonl")
    await other.append(UserMessage(content="另一个会话", timestamp=1))

    entered, gate = asyncio.Event(), asyncio.Event()
    stream = gated_stream(entered, gate)

    async def prepare(options, **kwargs):
        runtime = await runtime_factory(stream_fn=stream, root=options.root)
        runtime.agent.replace_messages(
            [
                UserMessage(content="问" * 200, timestamp=1),
                AssistantMessage(
                    content=[TextContent(text="答" * 200)],
                    provider="p",
                    model="m",
                    usage=Usage(),
                    stop_reason="stop",
                    timestamp=2,
                ),
            ]
        )
        chat = ChatController(runtime)
        services = AppServices(
            runtime=runtime,
            chat=chat,
            models=ModelManager(runtime),
            sessions=SessionManager(runtime),
        )
        return PreparedFrontend(
            runtime=runtime,
            broker=PermissionBroker(),
            chat=chat,
            services=services,
            commands=build_default_commands(services),
        )

    monkeypatch.setattr("zenagent.cli.rpc.host.prepare", prepare)

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    frames: list[dict] = []

    def write_line(line: str) -> None:
        frames.append(json.loads(line))

    slot = RuntimeSlot.adopt(await prepare(RuntimeOptions(root=alpha)), write_line=write_line)
    host = RpcHost(
        initial=slot,
        options=RuntimeOptions(root=alpha),
        read_line=queue.get,
        write_line=write_line,
    )
    running = asyncio.create_task(host.run())
    try:
        await queue.put(
            json.dumps(
                {
                    "type": "command",
                    "name": "compact",
                    "project": str(alpha),
                    "session": str(slot.runtime.session.path),
                    "id": "c",
                }
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=5)

        await queue.put(
            json.dumps(
                {
                    "type": "transcript",
                    "project": str(beta),
                    "session": str(other.path),
                    "id": "t",
                }
            )
        )
        viewed = await wait_for(frames, "t", timeout=2.0)
        assert viewed["ok"] is True
        assert viewed["resident"] is False
        assert all(frame.get("id") != "c" for frame in frames), "compact answered early"

        gate.set()
        compacted = await wait_for(frames, "c", timeout=5.0)
        assert compacted["ok"] is True
    finally:
        gate.set()
        await queue.put(None)
        await running
        await slot.runtime.close()
