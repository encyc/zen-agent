"""Private background slots: where automation rounds run (spec §7.5).

The host's resident slots serve the user's conversations; an automation round
needs one of its own so it can never evict or take over what the person is
looking at. This module drives the host's public slot registry (``host.slots``);
every function takes the ``host`` explicitly because spawning still goes
through the RPC build half (``host._spawn``).

Three facts shape it:

* a private slot is spawned but never *activated* (the registry's
  ``activate`` is never called): the user's current slot is untouched, and
  the automation's slot becomes claimable the moment the user opens its
  session through the normal path;
* a slot the user claimed is theirs — releasing it does nothing;
* a warm slot is a just-finished automation slot parked on a blank lazy
  session for the project's next round, dropped when cold or when the host
  needs the room (``SlotRegistry.make_room`` already prefers it: it is not
  pinned).
"""

from __future__ import annotations

import time
from pathlib import Path

from zenagent.cli.rpc.errors import Refusal
from zenagent.cli.rpc.slot import RuntimeSlot
from zenagent.project import project_key

__all__ = [
    "WARM_S",
    "evict_cold_warm_slots",
    "release_private_slot",
    "slot_is_claimed",
    "spawn_private_slot",
    "take_warm_slot",
    "warm_until",
]

#: How long a released automation slot is parked on a blank session for the
#: project's next round (a cold boot costs MCP connections and skill scans).
WARM_S = 900.0

#: ``slot.key`` → the monotonic deadline its warm parking expires at.
_warm_until: dict[str, float] = {}


def warm_until(key: str) -> float | None:
    """When this slot's warm parking expires (``None`` when not parked)."""
    return _warm_until.get(key)


async def spawn_private_slot(host, root: Path, session: Path) -> RuntimeSlot:
    """A new slot on ``session`` (which must exist), never activated.

    Raises ``Refusal(code="project_busy")`` when every slot is pinned by a
    run — the scheduler queues the round instead of touching the user's.
    """
    root = Path(root).resolve()
    session = Path(session)
    if not session.exists():
        raise Refusal(
            f"the run session does not exist yet: {session.name}",
            code="session_invalid",
        )
    # ``_spawn`` makes room (dropping idle slots) and refuses when everything
    # is pinned; it registers the slot but never activates it.
    return await host._spawn(root, resume=str(session), base=project_key(root))


def slot_is_claimed(host, slot: RuntimeSlot) -> bool:
    """Whether the user opened this slot's session (it is theirs now)."""
    return (
        host.slots.active is slot
        or host.slots.active_for(slot.project_key) is slot
    )


def take_warm_slot(host, root: Path) -> RuntimeSlot | None:
    """A parked, idle, unclaimed slot of this project, if one is warm."""
    key = project_key(Path(root).resolve())
    for slot in host.slots.values():
        if slot.project_key != key or slot.busy or slot_is_claimed(host, slot):
            continue
        if slot.key in _warm_until:
            return slot
    return None


async def release_private_slot(
    host, slot: RuntimeSlot, *, keep_warm_s: float = 0.0
) -> None:
    """Give the finished round's slot back: keep, park, or drop it.

    Claimed by the user → keep everything as it is (it is their session).
    Parked warm → switched onto a blank lazy session for the next round.
    Otherwise → closed.
    """
    if slot_is_claimed(host, slot):
        return
    if keep_warm_s > 0 and not slot.busy:
        await slot.runtime.switch_session(None)  # a fresh lazy session
        _warm_until[slot.key] = time.monotonic() + keep_warm_s
        return
    _warm_until.pop(slot.key, None)
    await host.slots.drop(slot.key)


async def evict_cold_warm_slots(host, now: float | None = None) -> int:
    """Close warm slots past their deadline; returns how many were closed."""
    moment = time.monotonic() if now is None else now
    closed = 0
    for key, deadline in list(_warm_until.items()):
        if deadline > moment:
            continue
        slot = host.slots.get(key)
        _warm_until.pop(key, None)
        if slot is None or slot.busy or slot_is_claimed(host, slot):
            continue
        await host.slots.drop(key)
        closed += 1
    return closed
