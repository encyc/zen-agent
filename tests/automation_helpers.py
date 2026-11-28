"""Shared helpers for the automations scheduler/exec/ops tests.

The fake `prepare` mirrors ``tests/test_automations_rpc.py`` (that file dies
with the v1 code in Task 12); `real_prepare` and `hanging_stream` wrap the
existing conftest fixtures for tests that drive actual runs.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from zenagent.app.bootstrap import PreparedFrontend
from zenagent.app.runtime import RuntimeOptions
from zenagent.cli.rpc.host import RpcHost
from zenagent.cli.rpc.slot import RuntimeSlot


class _Agent:
    is_streaming = False
    termination = "stop"

    def __init__(self) -> None:
        self.messages: list = []
        self.tools: list = []
        self.thinking: str | None = None
        self.model = SimpleNamespace(provider="p", id="m")

    def subscribe(self, listener) -> None:
        pass

    def unsubscribe(self, listener) -> None:
        pass

    def abort(self) -> None:
        pass


class _Runtime:
    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self.cwd = self.root
        self.agent = _Agent()
        self.session = SimpleNamespace(path=self.root / "sessions" / "s.jsonl")
        self.ask_handler: Any = None
        self.mode = "ask"
        self.warnings: list[str] = []
        self.run_scope: dict = {}
        self.current_run_id = ""

    async def switch_session(self, path) -> None:
        """Honor the resume a spawn asked for; ``None`` mints a blank name."""
        import time as _time

        if path is None:
            self.session = SimpleNamespace(
                path=self.root / "sessions" / f"warm-{_time.time_ns()}.jsonl"
            )
        else:
            self.session = SimpleNamespace(path=Path(path))

    async def close(self) -> None:
        pass


class _Chat:
    busy = False

    def reload_transcript(self) -> None:
        pass

    async def wait_for_idle(self) -> None:
        pass


class _Broker:
    def __init__(self) -> None:
        self.confirm: Any = None

    def set_confirm(self, fn) -> None:
        self.confirm = fn

    def set_mode(self, mode: str) -> None:
        self.mode = mode

    @property
    def gate(self):  # minimal duck-typing for reset_settings
        return SimpleNamespace(read_only=False, mode=self.mode)


def fake_prepare_factory(opened: dict[str, _Runtime] | None = None):
    """A ``prepare`` stand-in handing back fake runtimes; records opens."""
    opened = opened if opened is not None else {}

    async def fake_prepare(options, **kwargs):
        root = Path(options.root).resolve()
        runtime = opened.get(str(root))
        if runtime is None:
            runtime = _Runtime(root)
            opened[str(root)] = runtime
        if options.resume:
            runtime.session = SimpleNamespace(path=Path(str(options.resume)))
        return PreparedFrontend(
            runtime=runtime,
            broker=_Broker(),
            chat=_Chat(),
            services=SimpleNamespace(models=None, sessions=None),
        )

    return fake_prepare


async def make_host(
    tmp_path, monkeypatch=None, *, max_slots: int = 4, prepare=None
) -> tuple[RpcHost, list[dict]]:
    """An ``RpcHost`` with one resident slot plus the frames it writes.

    ``monkeypatch`` patches ``zenagent.cli.rpc.host.prepare`` so later
    ``_spawn`` calls (private slots) use the same fake; without it the real
    bootstrap runs and needs an API key. Hosts land in ``_CREATED_HOSTS`` so
    the conftest closer can release their runtimes after the test — a real
    bootstrap acquires the process-wide job manager and only ``close``
    gives it back.
    """
    import asyncio

    project = tmp_path / "alpha"
    (project / ".git").mkdir(parents=True, exist_ok=True)
    prepare = prepare or fake_prepare_factory()
    if monkeypatch is not None:
        monkeypatch.setattr("zenagent.cli.rpc.host.prepare", prepare)

    def write(line: str) -> None:
        writes.append(json.loads(line))

    writes: list[dict] = []
    prepared = await asyncio.ensure_future(prepare(RuntimeOptions(root=project)))
    slot = RuntimeSlot.adopt(prepared, write_line=write)
    host = RpcHost(
        initial=slot,
        options=RuntimeOptions(root=project),
        read_line=None,
        write_line=write,
        max_slots=max_slots,
    )
    _CREATED_HOSTS.append(host)
    return host, writes


#: Hosts this process's tests created and nobody closed yet (see make_host).
_CREATED_HOSTS: list[RpcHost] = []


async def call(host: RpcHost, writes: list[dict], request: dict) -> dict:
    """Send one frame and return the reply carrying its id."""
    before = len(writes)
    assert await host._handle_line(json.dumps(request))
    for frame in writes[before:]:
        if frame.get("id") == request.get("id") and frame.get("type") in (
            "result",
            "error",
        ):
            return frame
    raise AssertionError(
        f"no reply for {request.get('id')!r}; got {[f.get('id') for f in writes[before:]]}"
    )


def real_prepare(stream_fn):
    """A ``prepare`` driving the real bootstrap with the given model stream.

    ``views`` stays at its default (True): a private slot needs a
    ChatController to submit the round's prompt through.
    """

    async def prepare(options, **kwargs):
        from zenagent.app.bootstrap import prepare as bootstrap_prepare

        # Force, not setdefault: the host's _spawn passes its own
        # stream_fn=None, and the whole point of this wrapper is that every
        # runtime built here streams from the fake.
        kwargs["stream_fn"] = stream_fn
        return await bootstrap_prepare(options, **kwargs)

    return prepare


def hanging_stream():
    """A model stream that starts and never finishes (watchdog fodder)."""
    stream, _gate = gated_hanging_stream()
    return stream


def gated_hanging_stream():
    """A parked stream plus the gate that finishes it (start, then wait).

    ``Agent.abort`` is cooperative — a stream stuck on an await never yields,
    so nothing but releasing the gate ends the run. Tests that must keep a
    round alive for a while (stop, no-free-slot) hold the gate and set it
    when the scene is set; one ``set`` releases every run parked on it.
    """
    import asyncio

    from zenagent.events import AssistantEvent
    from zenagent.types import AssistantMessage, TextContent, Usage

    gate = asyncio.Event()

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[TextContent(text="")],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        await gate.wait()
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream, gate
