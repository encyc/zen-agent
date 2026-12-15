"""The desktop-only double gate for ``render_chart`` and its hot-recompose pref.

The CLI flag (``RuntimeOptions.desktop_charts``) is the entry-point gate: only
``zen rpc --desktop-charts`` may ever surface the tool, no matter what
``settings.json`` says. The pref is the user's switch; flipping it must
re-compose every resident slot's tool list without touching a running turn.
"""

from types import SimpleNamespace

import pytest

from zenagent import settings
from zenagent.app.runtime.skills_recompose import desktop_charts_enabled, recompose
from zenagent.app.runtime.types import RuntimeOptions
from zenagent.cli.rpc.ops_config import ConfigOps, _handle_prefs


def test_runtime_options_defaults_desktop_charts_false():
    assert RuntimeOptions().desktop_charts is False


@pytest.mark.parametrize(
    "opt_flag,pref_val,expected",
    [
        (False, True, False),
        (False, False, False),
        (True, True, True),
        (True, False, False),
    ],
)
def test_double_gate_matrix(monkeypatch, opt_flag, pref_val, expected):
    monkeypatch.setattr(
        settings,
        "get_pref",
        lambda k, d=None: pref_val if k == "desktop_charts" else d,
    )
    rt = SimpleNamespace(_options=RuntimeOptions(desktop_charts=opt_flag))
    assert desktop_charts_enabled(rt) is expected


def test_rpc_prefs_exposes_and_updates_desktop_charts():
    res = _handle_prefs({"type": "prefs"}, "req-1")
    assert res["ok"] is True
    assert res["prefs"]["desktop_charts"] is True

    res2 = _handle_prefs(
        {"type": "set_pref", "name": "desktop_charts", "value": False}, "req-2"
    )
    assert res2["ok"] is True
    assert res2["prefs"]["desktop_charts"] is False


async def test_recompose_registers_render_chart_only_when_gated_on(runtime_factory):
    runtime = await runtime_factory(desktop_charts=True)
    recompose(runtime)
    assert any(t.name == "render_chart" for t in runtime.agent.tools)

    settings.set_pref("desktop_charts", False)
    recompose(runtime)
    assert not any(t.name == "render_chart" for t in runtime.agent.tools)


async def test_recompose_never_registers_without_the_cli_flag(runtime_factory):
    # Even with prefs.desktop_charts=true, a non-desktop entry (no flag) is
    # hard-off: the entry gate wins over the persisted pref.
    settings.set_pref("desktop_charts", True)
    runtime = await runtime_factory()
    recompose(runtime)
    assert not any(t.name == "render_chart" for t in runtime.agent.tools)


class _FakeAgent:
    def __init__(self, streaming: bool) -> None:
        self.is_streaming = streaming


class _FakeRuntime:
    def __init__(self, streaming: bool) -> None:
        self.agent = _FakeAgent(streaming)
        self.recomposed = 0

    def _recompose(self) -> None:
        self.recomposed += 1


class _FakeSlot:
    def __init__(self, server) -> None:
        self.server = server


class _FakeHost:
    def __init__(self, servers) -> None:
        self.slots = {i: _FakeSlot(s) for i, s in enumerate(servers)}


class _FakeServer:
    """Weak-referenceable slot-server stand-in (``_SERVER_HOSTS`` key)."""

    def __init__(self, runtime) -> None:
        self.runtime = runtime
        self._closed = False
        self.sent: list[dict] = []

    def _send(self, frame) -> None:
        self.sent.append(frame)


async def test_prefs_frame_flags_pending_when_slot_is_running(monkeypatch):
    from zenagent.cli.rpc import ops_browser

    idle_runtime = _FakeRuntime(streaming=False)
    busy_runtime = _FakeRuntime(streaming=True)
    idle = _FakeServer(idle_runtime)
    busy = _FakeServer(busy_runtime)
    monkeypatch.setitem(ops_browser._SERVER_HOSTS, idle, _FakeHost([idle, busy]))

    await ConfigOps._prefs(
        idle,
        {"type": "set_pref", "name": "desktop_charts", "value": False},
        "req-3",
    )
    frame = idle.sent[-1]
    assert frame["ok"] is True
    # One slot is mid-turn: applied immediately on the idle one, flagged pending.
    assert frame["apply_pending"] is True
    assert idle_runtime.recomposed == 1
    assert busy_runtime.recomposed == 0

    # The busy slot catches up once its turn ends (same deferred-apply contract
    # as the plugin/browser pref flips).
    busy_runtime.agent.is_streaming = False
    (task,) = busy.__dict__["_pref_recompose_tasks"]
    await task
    assert busy_runtime.recomposed == 1
