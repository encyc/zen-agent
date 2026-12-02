"""Resident-slot bookkeeping: capacity, LRU, active routing, teardown.

One process can serve several projects (and several sessions of one project)
at a time. That policy — how many runtimes stay resident, which slot a
project's requests land on, which idle slot is evicted when the cap is hit,
and what "the last one" means after a close — has nothing to do with the
JSONL wire. It lives here so another host (a daemon, a bot, a test double)
can reuse it instead of copying ``cli/rpc/host.py`` (the gap recorded under
P1.5 in ``docs/frontend-matrix.md``).

The registry never builds a runtime and never imports the RPC layer: a slot
is anything matching :class:`Resident` (a key, a project key, a session path,
a busy/pinned answer and an async ``close``). :meth:`SlotRegistry.spawn`
takes the factory, so the RPC host keeps ``prepare`` /
``RuntimeSlot.adopt`` / approval wiring while a different host supplies a
different factory.

What stays in the host: parsing a request into a target, formatting frames,
and translating :class:`SlotsBusy` into its wire refusal. Move policy here,
not the protocol.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import (
    Awaitable,
    Callable,
    ItemsView,
    Iterator,
    KeysView,
    ValuesView,
)
from pathlib import Path
from typing import Generic, Protocol, TypeVar

__all__ = [
    "DEFAULT_MAX_SLOTS",
    "Resident",
    "SlotRegistry",
    "SlotsBusy",
]

#: Idle projects beyond this are evicted LRU (audit: cap, never unbounded).
DEFAULT_MAX_SLOTS = 4


class SlotsBusy(RuntimeError):
    """Every resident slot is pinned; evicting one would kill a run."""

    def __init__(self, max_slots: int) -> None:
        self.max_slots = max_slots
        super().__init__(f"all {max_slots} project slots are busy")


class Resident(Protocol):
    """What the registry needs from a slot (a runtime + its frame server)."""

    key: str
    root: Path
    project_key: str
    busy: bool
    pinned: bool
    #: Resolved transcript path; the identity routing matches on.
    session_path: str

    async def close(self) -> None: ...


SlotT = TypeVar("SlotT", bound=Resident)


class SlotRegistry(Generic[SlotT]):
    """The resident slots of one host, in least-recently-used order."""

    def __init__(
        self,
        *,
        max_slots: int = DEFAULT_MAX_SLOTS,
        initial: SlotT | None = None,
    ) -> None:
        self._max_slots = max(1, int(max_slots))
        self._slots: OrderedDict[str, SlotT] = OrderedDict()
        #: The slot plain requests land on (the last activated one).
        self._active: SlotT | None = None
        #: Per project, the slot its own requests land on.
        self._active_by_project: dict[str, SlotT] = {}
        if initial is not None:
            self._slots[initial.key] = initial
            self._active = initial
            self._active_by_project[initial.project_key] = initial

    # -- views --------------------------------------------------------------

    @property
    def max_slots(self) -> int:
        return self._max_slots

    @property
    def active(self) -> SlotT | None:
        return self._active

    def active_for(self, project_key: str) -> SlotT | None:
        """The slot a project's own requests land on, when one is resident."""
        return self._active_by_project.get(project_key)

    def __len__(self) -> int:
        return len(self._slots)

    def __iter__(self) -> Iterator[str]:
        return iter(self._slots)

    def __contains__(self, key: object) -> bool:
        return key in self._slots

    def __getitem__(self, key: str) -> SlotT:
        return self._slots[key]

    def get(self, key: str) -> SlotT | None:
        return self._slots.get(key)

    def keys(self) -> KeysView[str]:
        return self._slots.keys()

    def values(self) -> ValuesView[SlotT]:
        return self._slots.values()

    def items(self) -> ItemsView[str, SlotT]:
        return self._slots.items()

    # -- LRU order ----------------------------------------------------------

    def touch(self, key: str) -> SlotT | None:
        """Mark a slot as most recently used; returns it (``None`` if gone)."""
        slot = self._slots.get(key)
        if slot is not None:
            self._slots.move_to_end(key)
        return slot

    def activate(self, slot: SlotT, *, background: bool = False) -> None:
        """Make ``slot`` most recent, and its project's landing slot.

        ``background=True`` (a sibling session spawned for another pane, an
        automation slot) updates the project map but leaves the foreground
        slot alone.
        """
        self._slots.move_to_end(slot.key)
        self._active_by_project[slot.project_key] = slot
        if not background:
            self._active = slot

    # -- lifecycle ----------------------------------------------------------

    def free_key(self, base: str) -> str:
        """``base`` for a project's first slot, then ``base#2``, ``base#3``…"""
        if base not in self._slots:
            return base
        number = 2
        while f"{base}#{number}" in self._slots:
            number += 1
        return f"{base}#{number}"

    async def spawn(
        self,
        *,
        base: str,
        build: Callable[[str], Awaitable[SlotT]],
    ) -> SlotT:
        """Make room, allocate the key, and register the slot ``build`` returns.

        ``build(key)`` is the host's transport-specific half (prepare a
        runtime, adopt a slot, wire its frame server). It is awaited before
        registration, so a failed build leaves the registry untouched.
        """
        if len(self._slots) >= self._max_slots:
            await self.make_room()
        slot = await build(self.free_key(base))
        self._slots[slot.key] = slot
        return slot

    async def make_room(self) -> None:
        """Evict the oldest idle slot; raise :class:`SlotsBusy` if all pinned."""
        if len(self._slots) < self._max_slots:
            return
        for key, slot in list(self._slots.items()):
            if slot.pinned:
                continue
            await self.drop(key)
            return
        raise SlotsBusy(self._max_slots)

    async def drop(self, key: str) -> None:
        """Remove a slot, hand the foreground to the newest survivor, close it."""
        slot = self._slots.pop(key, None)
        if slot is None:
            return
        if self._active is slot:
            self._active = next(
                (other for other in reversed(self._slots.values())), None
            )
        if self._active_by_project.get(slot.project_key) is slot:
            sibling = next(
                (
                    other
                    for other in reversed(self._slots.values())
                    if other.project_key == slot.project_key
                ),
                None,
            )
            if sibling is not None:
                self._active_by_project[slot.project_key] = sibling
            else:
                self._active_by_project.pop(slot.project_key, None)
        await slot.close()

    async def close_all(self) -> None:
        """Forget every slot first, then close them (close calls back in)."""
        slots = list(self._slots.values())
        self._slots.clear()
        self._active = None
        self._active_by_project.clear()
        for slot in slots:
            await slot.close()

    # -- lookup -------------------------------------------------------------

    def holder(self, root: Path, session: str) -> SlotT | None:
        """The resident slot already sitting on ``session`` in ``root``."""
        for slot in self._slots.values():
            if Path(slot.root).resolve() != root:
                continue
            if slot.session_path == session:
                return slot
        return None

    def session_holder(
        self, session: str, project_key: str | None = None
    ) -> SlotT | None:
        """The slot holding ``session``, optionally narrowed to one project."""
        try:
            target = str(Path(session).expanduser().resolve())
        except Exception:  # noqa: BLE001 - a bad path is simply unroutable
            return None
        for slot in self._slots.values():
            if project_key is not None and slot.project_key != project_key:
                continue
            if slot.session_path == target:
                return slot
        return None
