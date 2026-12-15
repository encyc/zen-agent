"""The TUI adopts the frontend stack ``prepare()`` built, not a second copy.

Every interactive surface gets ``chat``/``services``/``commands`` from the one
bootstrap. The TUI used to pass ``views=False`` and rebuild all three inside
the app, which meant a service added to ``prepare()`` existed for REPL and RPC
but silently not for the TUI.
"""

from types import SimpleNamespace

from zenagent.app.chat import ChatController
from zenagent.app.runtime.bootstrap import PreparedFrontend
from zenagent.cli.tui import run as tui_run
from zenagent.cli.tui.app import ZenAgentApp


async def test_the_app_adopts_the_prepared_stack(fake_runtime):
    chat = ChatController(fake_runtime)
    services = SimpleNamespace(models=object(), sessions=object())
    commands = object()

    app = ZenAgentApp(fake_runtime, chat=chat, services=services, commands=commands)

    assert app.chat is chat
    assert app.models is services.models
    assert app.sessions is services.sessions
    assert app.commands is commands
    # The repaint callback belongs to the app, whichever path built the chat.
    assert chat.on_change == app._on_change


async def test_run_tui_session_hands_the_prepared_stack_to_the_app(monkeypatch):
    seen: dict = {}

    class FakeApp:
        exit_summary = None

        async def run_async(self) -> None:
            return None

        async def request_tool_approval(self, *args, **kwargs):
            return "deny"

    def fake_app(runtime, **kwargs):
        seen["runtime"] = runtime
        seen.update(kwargs)
        return FakeApp()

    class FakeBroker:
        def set_confirm(self, confirm):
            seen["confirm"] = confirm

    prepared = PreparedFrontend(
        runtime=object(),
        broker=FakeBroker(),
        chat=object(),
        services=object(),
        commands=object(),
    )
    monkeypatch.setattr(tui_run, "ZenAgentApp", fake_app)

    assert await tui_run.run_tui_session(prepared) == 0
    assert seen["chat"] is prepared.chat
    assert seen["services"] is prepared.services
    assert seen["commands"] is prepared.commands
