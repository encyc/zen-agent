"""Slow slash commands, and cancelling them.

``/compact`` and ``/handoff`` spend their time inside a provider call — tens of
seconds on a large transcript. Running them on the read loop held every other
request behind the summary (a status poll, a transcript read, the click that
switches to another session), because one ``zen rpc`` process serves every
session over one stdio pipe.

This module is a mixin on ``RpcServer`` for the same reason ``ops_*.py`` is:
``server.py`` is at its architecture cap and may only shrink. It owns the
task registry, the busy accounting that goes with it, the cancel branch, and
the teardown that has to settle a compaction before the writer disappears.
"""

from __future__ import annotations

import asyncio

from zenagent.cli.rpc.errors import failure_frame

#: Slash commands whose handler streams a provider completion for seconds.
#: They run off the read loop (see ``_command_request``).
SLOW_COMMANDS = frozenset({"compact", "handoff"})


class SlowCommandOps:
    """Slow-command task registry and cancellation, mixed into ``RpcServer``."""

    def _init_slow(self) -> None:
        #: Keyed by command name, one per name at a time.
        self._slow: dict[str, asyncio.Task] = {}

    @property
    def compacting(self) -> bool:
        """True while a slow command (a compaction) is still in flight."""
        return any(not task.done() for task in self._slow.values())

    def _compaction_in_flight(self):
        """True for a manual *or* an automatic compaction."""
        if self.compacting:
            return True
        # ``getattr``: hosts and tests may hand the slot a reduced chat double.
        return bool(getattr(self.chat, "compacting", False))

    async def _command_request(self, request, request_id):
        """Answer one ``command`` frame.

        Commands that spend their time in a provider call run as tasks, so the
        read loop keeps serving. The result frame still carries the request id,
        so the frontend's promise resolves when the work is done; everything
        else is answered meanwhile.
        """
        name = request.get("name")
        if not isinstance(name, str) or name not in SLOW_COMMANDS:
            return await self._command(request, request_id)
        running = self._slow.get(name)
        if running is not None and not running.done():
            self._send(
                {
                    "type": "error",
                    "id": request_id,
                    "message": f"{name} is already running",
                }
            )
            return True
        task = asyncio.create_task(self._slow_command(request, request_id))
        self._slow[name] = task

        def _forget(done: asyncio.Task, *, key: str = name) -> None:
            # Only drop our own entry: a newer task for the same command may
            # already have replaced it.
            if self._slow.get(key) is done:
                self._slow.pop(key, None)

        task.add_done_callback(_forget)
        return True

    async def _slow_command(self, request, request_id):
        """Run a slow command to completion; it answers with its own frame."""
        try:
            await self._command(request, request_id)
        except Exception as exc:  # noqa: BLE001 - a task must not die silently
            self._send(
                failure_frame(
                    request_id,
                    code="command_failed",
                    message="command failed",
                    exc=exc,
                    op="command",
                )
            )

    def _cancel_request(self, request_id):
        """Answer one ``cancel`` frame; always True (the loop keeps going).

        A run may have been started by a retry session op or a queued
        follow-up, in which case ``_task`` is None but the agent is busy. A
        compaction is neither: it owns its own token, and aborting the agent
        would not stop it.
        """
        cancel_compaction = getattr(self.chat, "cancel_compaction", None)
        if cancel_compaction is not None and cancel_compaction():
            self._send(
                {"type": "result", "id": request_id, "ok": True, "cancelled": True}
            )
            return True
        if self.busy:
            from zenagent.app.runtime.browser_wiring import clear_takeover

            clear_takeover(getattr(self, "runtime", None))
            self.agent.abort()
            self._send(
                {"type": "result", "id": request_id, "ok": True, "cancelled": True}
            )
            return True
        self._send(
            {"type": "result", "id": request_id, "ok": True, "cancelled": False}
        )
        return True

    async def _shutdown_slow(self):
        """Settle in-flight slow commands before the writer goes away."""
        if not self._slow:
            return
        # A compaction is a provider call, not a run: abort its token so the
        # task settles, then collect it.
        if self.chat is not None:
            self.chat.cancel_compaction()
        pending = [task for task in self._slow.values() if not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._slow.clear()
