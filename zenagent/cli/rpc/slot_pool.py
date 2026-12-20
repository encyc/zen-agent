"""Slot lifecycle: private automation slots, warm parking, idle reaping.

The host's resident slots serve the user's conversations; an automation round
needs one of its own so it can never take over what the person is looking at.
This module drives the host's public slot registry (``host.slots``); every
function takes the ``host`` explicitly because spawning still goes through the
RPC build half (``host._spawn``).

Four facts shape it:

* a private slot is spawned but never *activated* (the registry's
  ``activate`` is never called): the user's current slot is untouched, and
  the automation's slot becomes claimable the moment the user opens its
  session through the normal path;
* a slot the user claimed is theirs — releasing it does nothing;
* a warm slot is a just-finished automation slot parked on a blank lazy
  session for the project's next round;
* there is no capacity limit, so an idle slot is what gives memory back: one
  sweep closes every unclaimed runtime that has sat idle for ``WARM_S``. The
  slot the person is on — or last used for that project — always stays warm,
  because that is the one the next message lands on.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from zenagent.cli.rpc.errors import Refusal
from zenagent.cli.rpc.slot import RuntimeSlot
from zenagent.project import project_key
from zenagent.subagent.registry import get_subagent_manager

__all__ = [
    "REAP_INTERVAL_S",
    "WARM_S",
    "reap_idle_loop",
    "release_private_slot",
    "slot_is_claimed",
    "spawn_private_slot",
    "sweep_idle_slots",
    "take_warm_slot",
]

#: How long an idle slot stays warm before the sweeper closes it (a cold boot
#: costs MCP connections and skill scans, so 15 minutes of thinking is free).
WARM_S = 900.0

#: How often the host runs :func:`sweep_idle_slots`.
REAP_INTERVAL_S = 60.0

#: ``slot.key`` → the monotonic deadline its warm parking expires at.
_warm_until: dict[str, float] = {}

#: ``slot.key`` → when the sweeper first saw the slot idle.
_idle_since: dict[str, float] = {}


async def spawn_private_slot(host, root: Path, session: Path) -> RuntimeSlot:
    """A new slot on ``session`` (which must exist), never activated.

    The host has no capacity, so this always succeeds; it refuses only when
    the session file is missing.
    """
    root = Path(root).resolve()
    session = Path(session)
    if not session.exists():
        raise Refusal(
            f"the run session does not exist yet: {session.name}",
            code="session_invalid",
        )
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


def _slot_has_running_subagent(slot: RuntimeSlot) -> bool:
    agent = getattr(slot.runtime, "agent", None)
    wake_owner = getattr(agent, "_wake_owner", None)
    if wake_owner is None:
        return False
    try:
        return get_subagent_manager().has_running(wake_owner())
    except RuntimeError:
        return False


def _slot_has_running_swarm(slot: RuntimeSlot) -> bool:
    swarm = getattr(slot.runtime, "swarm", None)
    if swarm is None:
        return False
    working = getattr(swarm, "has_working_members", False)
    return bool(working() if callable(working) else working)


async def sweep_idle_slots(host, now: float | None = None) -> int:
    """Close every unclaimed slot that has been idle past ``WARM_S``.

    Busy slots and the person's own slots never close. The idle clock starts
    at the first sweep that sees a slot free, so a slot closes between
    ``WARM_S`` and ``WARM_S`` + one sweep interval after its run ends.
    Returns how many slots were closed.
    """
    moment = time.monotonic() if now is None else now
    closed = 0
    for slot in list(host.slots.values()):
        if (
            slot.busy
            or slot_is_claimed(host, slot)
            or _slot_has_running_subagent(slot)
            or _slot_has_running_swarm(slot)
        ):
            _idle_since.pop(slot.key, None)
            continue
        since = _idle_since.setdefault(slot.key, moment)
        if moment - since < WARM_S:
            continue
        _idle_since.pop(slot.key, None)
        _warm_until.pop(slot.key, None)
        await host.slots.drop(slot.key)
        closed += 1
    return closed


async def reap_idle_loop(host) -> None:
    """Sweep on a timer until cancelled; nothing else gives memory back."""
    while True:
        await asyncio.sleep(REAP_INTERVAL_S)
        try:
            await sweep_idle_slots(host)
        except Exception as exc:  # noqa: BLE001 - one bad close must not stop the sweep
            if host._warn is not None:
                host._warn(f"idle slot reap failed: {exc}")
