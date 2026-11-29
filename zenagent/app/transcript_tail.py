"""The transcript's unwritten tail: what a run still owes the session file.

A session file is written one line per message, as the message ends. This
module owns the two reasons that write cannot be a bare ``append`` at the call
site:

* a write the disk refused — the unwritten remainder is retried by the next
  message, ``agent_end`` or ``close``, never dropped;
* a writer that needs the file current *now* — a rewind's branch record
  addresses it by position, ``close`` is the last chance, and a session switch
  must land the tail in the session it came from.

:meth:`TranscriptTail.record` *schedules* the write instead of awaiting it.
The caller is an ``Agent`` event listener, and listeners run inside
``Agent._dispatch``: an awaited disk write there sits between the run and its
abort handling, which is the shape ``797e0667`` reverted as "flushing inside
this subscriber deadlocks the takeover/abort path". It never was a deadlock —
the test that hung keyed "should I wait for an abort" off a shared call
counter, so a run aborted before its first request left the counter one behind
and the next fake turn waited forever — but scheduling is still the right seam:
the event pump never waits on a disk, and a hard kill loses at most the message
that just ended instead of the whole run.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zenagent.agent.session import Session
    from zenagent.types import Message

__all__ = ["TranscriptTail"]

_log = logging.getLogger(__name__)


class TranscriptTail:
    """Messages a run has announced but the session file has not taken yet."""

    def __init__(
        self,
        *,
        session: Callable[[], Session],
        on_failure: Callable[[OSError], None],
    ) -> None:
        #: Resolves the session in context at write time, so a scheduled write
        #: created before a switch cannot land in the file the switch retargets.
        self._session = session
        self._on_failure = on_failure
        self._messages: list[Message] = []
        self._lock: asyncio.Lock | None = None
        self._scheduled: asyncio.Task | None = None

    def __bool__(self) -> bool:
        return bool(self._messages)

    def __len__(self) -> int:
        return len(self._messages)

    @property
    def messages(self) -> list[Message]:
        """The messages still owed, in order (tests and diagnostics)."""
        return list(self._messages)

    # -- producer -----------------------------------------------------------

    def record(self, event) -> None:
        """Remember a message that just ended, then schedule its write.

        ``agent_end`` alone cannot serve this: an agentic run can talk for an
        hour, and until it ends a brand-new session has no file at all.
        """
        message = getattr(event, "message", None)
        if event.type != "message_end" or message is None:
            return
        self._messages.append(message)
        self._schedule()

    def _schedule(self) -> None:
        if self._scheduled is not None and not self._scheduled.done():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop (a synchronous embedder): the next flush lands it
        self._scheduled = asyncio.create_task(self._drain_scheduled())

    async def _drain_scheduled(self) -> None:
        try:
            # A message that ended during the previous pass was appended after
            # its snapshot; the next pass takes it. A refused write leaves the
            # remainder for ``agent_end``/``close`` instead of spinning here.
            while self._messages:
                if not await self.flush():
                    return
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a background writer never kills the run
            _log.exception("scheduled transcript write failed")
        finally:
            self._scheduled = None

    # -- writers ------------------------------------------------------------

    async def flush(self, session: Session | None = None) -> bool:
        """Write the tail, in order. ``False`` means a write was refused.

        One lock serializes every writer — the scheduled drain, ``agent_end``,
        a rewind, a switch, ``close`` — so the order in the file is the order
        the messages were announced. It is held only across the writes, never
        across waiting for a run, so a background write cannot stall an abort.
        """
        if self._lock is None:
            self._lock = asyncio.Lock()
        target = session if session is not None else self._session()
        async with self._lock:
            return await self._drain(target)

    async def _drain(self, session: Session) -> bool:
        """The drain itself; the caller holds the lock.

        The tail comes off :attr:`_messages` before the writes so a message
        that ends mid-drain appends behind it instead of being written twice.
        Anything that interrupts the drain — a disk error *or* a cancellation
        (``close`` cancels the ticker's task) — hands its remainder back at the
        front, preserving order, so an interrupted write degrades to
        "still pending" instead of losing the tail.
        """
        pending = self._messages
        self._messages = []
        for index, message in enumerate(pending):
            try:
                await session.append(message)
            except OSError as exc:
                self._on_failure(exc)
                self._messages = pending[index:] + self._messages
                return False
            except BaseException:
                self._messages = pending[index:] + self._messages
                raise
        return True

    async def join(self) -> None:
        """Wait for a scheduled write that is still running (shutdown).

        The task swallows its own failures, so a refused write is already the
        tail's problem by the time this returns.
        """
        task = self._scheduled
        if task is not None and not task.done():
            with contextlib.suppress(Exception):
                await task

    def clear(self) -> None:
        """Drop the tail: the switch landed it, or gave up on what failed."""
        self._messages = []
