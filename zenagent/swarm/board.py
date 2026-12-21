"""Shared swarm message board with append-only JSONL persistence and async wakeups."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import suppress
from pathlib import Path

from zenagent.swarm.types import BoardMessage, parse_mentions

__all__ = ["BoardStore"]


class BoardStore:
    """Append-only message board backed by ``board.jsonl`` with event-driven wait."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = asyncio.Lock()
        self._cond = asyncio.Condition()
        self._messages: list[BoardMessage] = []
        self._load_existing()

    @property
    def path(self) -> Path:
        return self._path

    def head_seq(self) -> int:
        """Return the highest message sequence number, or 0 when empty."""
        return self._messages[-1].seq if self._messages else 0

    async def append(
        self,
        author: str,
        text: str,
        *,
        kind: str = "message",
        mentions: tuple[str, ...] | None = None,
    ) -> BoardMessage:
        """Assign the next sequence number, persist to disk, and wake waiters."""
        async with self._lock:
            seq = self.head_seq() + 1
            msg = BoardMessage(
                seq=seq,
                ts=time.time(),
                author=author,
                text=text,
                mentions=mentions if mentions is not None else parse_mentions(text),
                kind=kind,
            )
            self._path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(msg.to_json(), ensure_ascii=False) + "\n"
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
            self._messages.append(msg)
        await self.notify_all()
        return msg

    def read(
        self,
        *,
        since: int | None = None,
        limit: int = 20,
        seqs: list[int] | None = None,
    ) -> list[BoardMessage]:
        """Read messages by explicit sequence numbers, after ``since``, or latest."""
        if seqs is not None:
            by_seq = {msg.seq: msg for msg in self._messages}
            return [by_seq[seq] for seq in seqs if seq in by_seq]
        if limit <= 0:
            return []
        if since is not None:
            return [msg for msg in self._messages if msg.seq > since][:limit]
        return list(self._messages[-limit:])

    async def wait_for(
        self,
        member: str,
        *,
        since: int,
        mentions_only: bool = True,
        cancel_event: asyncio.Event | None = None,
    ) -> list[BoardMessage]:
        """Suspend until a matching post arrives with ``seq > since`` or cancelled.

        Checks existing messages first under the condition lock so posts that
        arrived while the caller was working are returned immediately without
        missing a wakeup. When woken, returns all messages with ``seq > since``
        so the member receives full surrounding context.
        """
        if cancel_event is not None and cancel_event.is_set():
            return []

        cancel_task: asyncio.Task[None] | None = None
        if cancel_event is not None:
            cancel_task = asyncio.create_task(self._bridge_cancel(cancel_event))

        try:
            async with self._cond:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        return []
                    newer = [msg for msg in self._messages if msg.seq > since]
                    if any(
                        self._matches(msg, member, mentions_only=mentions_only)
                        for msg in newer
                    ):
                        return newer
                    await self._cond.wait()
        finally:
            if cancel_task is not None:
                cancel_task.cancel()
                with suppress(asyncio.CancelledError):
                    await cancel_task

    async def notify_all(self) -> None:
        """Broadcast a wakeup to all coroutines waiting on the board."""
        async with self._cond:
            self._cond.notify_all()

    async def _bridge_cancel(self, cancel_event: asyncio.Event) -> None:
        await cancel_event.wait()
        await self.notify_all()

    @staticmethod
    def _matches(msg: BoardMessage, member: str, *, mentions_only: bool) -> bool:
        if msg.author == member:
            return False
        if not mentions_only:
            return True
        return member in msg.mentions or "all" in msg.mentions

    def _load_existing(self) -> None:
        if not self._path.is_file():
            return
        try:
            raw_text = self._path.read_text(encoding="utf-8")
        except OSError:
            return
        loaded: list[BoardMessage] = []
        for raw_line in raw_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            try:
                loaded.append(BoardMessage.from_json(payload))
            except (KeyError, TypeError, ValueError):
                continue
        self._messages = loaded
