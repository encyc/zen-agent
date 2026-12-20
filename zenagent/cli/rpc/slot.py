"""One resident runtime and its RPC server.

A slot is the unit the host opens and evicts. Everything that used to be
process-scoped in ``zen rpc`` — the in-flight run, text buffer, approval and
ask futures — belongs to a slot now. A project may own several slots, one per
live session.

A slot can also go *unattended* for one automation round (``set_unattended``):
its confirm hook and ask handler detach, so nothing waits on a UI nobody is
looking at, and reattach afterwards so the user can keep chatting here.
"""

from __future__ import annotations

import inspect
import time
from pathlib import Path
from typing import TYPE_CHECKING

from zenagent.cli.rpc.server import RpcServer
from zenagent.project import project_key

if TYPE_CHECKING:
    from zenagent.app.permissions import PermissionBroker
    from zenagent.app.runtime.bootstrap import PreparedFrontend
    from zenagent.app.runtime.core import Runtime, RuntimeOptions

#: Matches ``RpcServer``'s default approval timeout.
DEFAULT_APPROVAL_TIMEOUT_S = 120.0


class RuntimeSlot:
    """A resident runtime and everything its server owns."""

    def __init__(
        self,
        *,
        root: Path,
        server: RpcServer,
        key: str | None = None,
        opened_at: float | None = None,
    ) -> None:
        self.root = Path(root)
        #: Registry key: the project key for a project's first slot, then
        #: ``<project key>#2``, ``#3``… for extra sessions of the same project.
        self.key = key or project_key(self.root)
        self.server = server
        self.opened_at = time.monotonic() if opened_at is None else opened_at
        #: Set by :meth:`adopt`; the approval broker this slot was born with.
        self.broker: PermissionBroker | None = None
        #: The ``provider/model-id`` this slot booted on — what
        #: :meth:`reset_settings` returns to after a job-pinned round.
        self.boot_model: str | None = None

    @property
    def project_key(self) -> str:
        return project_key(self.root)

    @classmethod
    def adopt(
        cls,
        prepared: PreparedFrontend,
        *,
        write_line,
        approval_timeout_s: float = DEFAULT_APPROVAL_TIMEOUT_S,
        key: str | None = None,
    ) -> RuntimeSlot:
        """Wire one prepared frontend into a slot."""
        runtime = prepared.runtime
        root = Path(runtime.root).resolve()
        chat = prepared.chat
        services = prepared.services
        server = RpcServer(
            runtime=runtime,
            read_line=None,
            write_line=write_line,
            chat=chat,
            models=services.models if services is not None else None,
            sessions=services.sessions if services is not None else None,
            commands=prepared.commands,
            approval_timeout_s=approval_timeout_s,
            project=str(runtime.root),
            identity=key,
        )
        prepared.broker.set_confirm(server.confirm)
        runtime.ask_handler = server.ask
        slot = cls(root=root, server=server, key=key)
        slot.broker = prepared.broker
        from zenagent.providers.catalog import model_ref

        model = getattr(runtime.agent, "model", None)
        try:
            slot.boot_model = model_ref(model) if model is not None else None
        except AttributeError:
            # A test double's model namespace without .provider — remember the
            # id only; a real agent always round-trips through model_ref.
            slot.boot_model = getattr(model, "id", None)
        return slot

    def set_unattended(self, unattended: bool) -> None:
        """Detach the interactive surface for an unattended round, or restore it.

        ``True`` drops the broker's confirm hook and the ask handler: a
        confirm-level verdict is refused *at once* with its reason (no
        approval card waiting out a 120s timeout) and ``ask`` reports that no
        UI exists. ``False`` reattaches both, so the user can keep chatting
        in this session afterwards.
        """
        assert self.broker is not None  # adopt always sets it
        if unattended:
            self.broker.set_confirm(None)
            self.runtime.ask_handler = None
        else:
            self.broker.set_confirm(self.server.confirm)
            self.runtime.ask_handler = self.server.ask

    def reset_settings(self, options: RuntimeOptions) -> None:
        """Back to what a fresh slot built from ``options`` would carry.

        Mode first, then read-only — ``set_mode`` lifts a read-only flag by
        design. Thinking and the model go back to the boot values, so one
        automation round cannot leave the user's next conversation on the
        job's pinned model or thinking level.
        """
        from zenagent.app.models import apply_model_switch, clear_model_selection
        from zenagent.app.modes import resolve_mode
        from zenagent.app.support import model_ref_of

        mode = (
            resolve_mode(
                explicit=options.mode, assume_yes=False, read_only=options.read_only
            )
            or "ask"
        )
        self.runtime.set_mode(mode)
        gate = getattr(self.broker, "gate", None)
        if gate is not None:
            gate.read_only = bool(options.read_only)
        self.runtime.agent.thinking = (
            None if options.thinking in (None, "off") else options.thinking
        )
        target = options.model_id or self.boot_model
        current = self.runtime.agent.model
        if target and model_ref_of(current) != target:
            apply_model_switch(
                self.runtime.agent,
                self.runtime.catalog,
                self.runtime.guard,
                target,
            )
        elif not target and current is not None:
            # The slot booted with no model (desktop keyless boot) and an
            # automation round pinned one: go back to "nothing selected" so the
            # user's next conversation is not left on the job's model.
            clear_model_selection(self.runtime)

    @property
    def runtime(self) -> Runtime:
        return self.server.runtime

    @property
    def chat(self):
        return self.server.chat

    @property
    def busy(self) -> bool:
        """A run, a queued follow-up or a compaction owns this slot."""
        return self.server.busy or bool(self.chat is not None and self.chat.busy)

    @property
    def session_path(self) -> str:
        """The resolved transcript path; the identity request routing matches."""
        return str(Path(self.runtime.session.path).expanduser().resolve())

    @property
    def pinned(self) -> bool:
        """True while the slot must not be evicted (a run owns it)."""
        return self.busy

    async def close(self) -> None:
        """Deny pending prompts and close the runtime."""
        from zenagent.cli.rpc.ops_ext import run_slot_close
        from zenagent.cli.rpc.ops_swarm import detach_slot_swarm_listeners

        detach_slot_swarm_listeners(self)
        await self.server._shutdown()
        await run_slot_close(self)
        bridge = getattr(self.runtime, "swarm", None)
        shutdown = getattr(bridge, "shutdown", None)
        if inspect.iscoroutinefunction(shutdown):
            await shutdown()
        self.runtime.ask_handler = None
        await self.runtime.close()
