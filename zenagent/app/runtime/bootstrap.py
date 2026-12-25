"""One bootstrap sequence for every frontend.

REPL, TUI, RPC and headless all used to copy the same ritual: build a
permission broker from the user config, build ``RuntimeOptions``, call
``Runtime.bootstrap``, then wire ``ChatController``/``AppServices``/
``build_default_commands``. Four copies had already drifted once (only RPC
forwarded ``read_only`` into the gate). This module is the single sequence:

    broker → Runtime.bootstrap → ChatController → AppServices → commands

Interactive callbacks (``broker.set_confirm``, ask handlers) stay with the
frontend that owns the UI surface — they are attached to the returned
:class:`PreparedFrontend`, never built here. Per-mode differences live in the
caller's ``RuntimeOptions``; headless passes ``views=False`` because a one-shot
run needs no view models.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from zenagent.app.automation import run as _automation_run
from zenagent.app.chat import ChatController
from zenagent.app.commands.registry import (
    AppServices,
    CommandRegistry,
    build_default_commands,
)
from zenagent.app.models import ModelManager
from zenagent.app.permissions import PermissionBroker, build_broker_for
from zenagent.app.runtime import assembly as runtime_assembly
from zenagent.app.runtime.assembly import assemble
from zenagent.app.runtime.core import Runtime, RuntimeOptions
from zenagent.app.runtime.run_wiring import attach_run_recorder
from zenagent.app.sessions.manager import SessionManager

if TYPE_CHECKING:
    from zenagent.providers.catalog import ProviderConfig
from zenagent.providers.registry import StreamFn

__all__ = ["PreparedFrontend", "adopt_frontend_stack", "assemble", "prepare"]


@dataclass
class PreparedFrontend:
    """What every frontend needs before it builds its UI surface.

    ``chat``/``services``/``commands`` are ``None`` for headless runs
    (``views=False``): a one-shot prompt subscribes its own output printer
    and never renders view models.
    """

    runtime: Runtime
    broker: PermissionBroker
    chat: ChatController | None = None
    services: AppServices | None = None
    commands: CommandRegistry | None = None


def adopt_frontend_stack(
    runtime: Runtime,
    *,
    chat: ChatController | None = None,
    services: AppServices | None = None,
    commands: CommandRegistry | None = None,
    background_wakeup: bool = True,
) -> tuple[ChatController, AppServices, CommandRegistry]:
    """The chat/service stack a frontend drives, built only where it is missing.

    A frontend that already holds part of the stack must not rebuild the rest:
    a service added here would then exist for some surfaces and silently not
    for others. The TUI used to rebuild the whole stack for exactly that
    reason, so the pieces it was handed win.
    """
    if chat is None:
        chat = (
            ChatController(runtime)
            if background_wakeup
            else ChatController(runtime, background_wakeup=False)
        )
    if services is None:
        services = AppServices(
            runtime=runtime,
            chat=chat,
            models=ModelManager(runtime),
            sessions=SessionManager(runtime),
        )
    if commands is None:
        commands = build_default_commands(services)
    return chat, services, commands


async def prepare(
    options: RuntimeOptions,
    *,
    stream_fn: StreamFn | None = None,
    assume_yes: bool = False,
    allow_missing_key: bool = False,
    views: bool = True,
    background_wakeup: bool = True,
    provider_overrides: dict[str, ProviderConfig] | None = None,
) -> PreparedFrontend:
    """Broker + bootstrap + (optional) view stack, in one documented order.

    ``read_only``/``allow_*``/``mode`` are read from ``options`` and forwarded
    to both the broker and the runtime — one source, no per-frontend drift.
    Bootstrap warnings stay with the caller (each frontend formats them its
    own way).
    """
    if options.app is not None:
        from zenagent import project

        project.configure_app_dirs(
            options.app.home_dir_name, options.app.project_dir_name
        )
    project_cwd = Path(options.root) if options.root is not None else None
    broker = build_broker_for(
        user_config=runtime_assembly.load_user_config(cwd=project_cwd),
        mode=options.mode or "ask",
        read_only=options.read_only,
        assume_yes=assume_yes,
        allow_dangerous=options.allow_dangerous,
        allow_outside=options.allow_outside,
        allow_destructive=options.allow_destructive,
        allow_protected=options.allow_protected,
        cwd=project_cwd,
    )
    runtime = await Runtime.bootstrap(
        options,
        stream_fn=stream_fn,
        assume_yes=assume_yes,
        gate=broker,
        allow_missing_key=allow_missing_key,
        provider_overrides=provider_overrides,
    )
    attach_run_recorder(runtime)
    if not views:
        return PreparedFrontend(runtime=runtime, broker=broker)

    chat, services, commands = adopt_frontend_stack(
        runtime, background_wakeup=background_wakeup
    )
    return PreparedFrontend(
        runtime=runtime, broker=broker, chat=chat, services=services, commands=commands
    )


async def _prepare_for_automation(
    options: RuntimeOptions, **kwargs
) -> PreparedFrontend:
    """Dynamic delegate so ``monkeypatch.setattr(bootstrap, 'prepare', ...)`` works."""
    return await prepare(options, **kwargs)


_automation_run.register_headless_preparer(_prepare_for_automation)
