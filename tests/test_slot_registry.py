"""The slot registry: capacity, LRU and active routing without a wire."""

from __future__ import annotations

from pathlib import Path

import pytest

from zenagent.app.runtime.slot_registry import SlotRegistry
from zenagent.project import project_key


class FakeSlot:
    """The registry's contract without a runtime, a server or a socket."""

    def __init__(
        self,
        key: str,
        root: Path,
        *,
        session: str = "s.jsonl",
        busy: bool = False,
    ) -> None:
        self.key = key
        self.root = root
        self.project_key = project_key(root)
        self.session_path = str((root / session).resolve())
        self._busy = busy
        self.closed = 0

    @property
    def busy(self) -> bool:
        return self._busy

    @property
    def pinned(self) -> bool:
        return self._busy

    async def close(self) -> None:
        self.closed += 1


async def _spawn(registry: SlotRegistry, root: Path, *, busy: bool = False) -> FakeSlot:
    async def build(key: str) -> FakeSlot:
        return FakeSlot(key, root, busy=busy)

    return await registry.spawn(base=project_key(root), build=build)


def test_the_initial_slot_is_active_and_project_mapped(tmp_path: Path) -> None:
    slot = FakeSlot("p", tmp_path / "p")
    registry = SlotRegistry(initial=slot)

    assert registry.active is slot
    assert registry.active_for(slot.project_key) is slot
    assert len(registry) == 1
    assert "p" in registry


async def test_activation_moves_the_foreground_and_the_project_map(
    tmp_path: Path,
) -> None:
    registry = SlotRegistry()
    alpha = await _spawn(registry, tmp_path / "alpha")
    beta = await _spawn(registry, tmp_path / "beta")

    registry.activate(alpha)
    assert registry.active is alpha
    assert registry.active_for(alpha.project_key) is alpha

    registry.activate(beta, background=True)
    assert registry.active is alpha
    assert registry.active_for(beta.project_key) is beta

    registry.activate(beta)
    assert registry.active is beta


async def test_free_key_numbers_the_siblings_of_one_project(tmp_path: Path) -> None:
    registry = SlotRegistry()
    root = tmp_path / "repo"
    base = project_key(root)

    first = await _spawn(registry, root)
    second = await _spawn(registry, root)

    assert (first.key, second.key) == (base, f"{base}#2")
    assert registry.free_key(base) == f"{base}#3"


async def test_spawn_never_evicts_and_never_refuses(tmp_path: Path) -> None:
    """No capacity: every opened session keeps its runtime until it is closed."""
    registry = SlotRegistry()
    busy = await _spawn(registry, tmp_path / "busy", busy=True)
    idle = await _spawn(registry, tmp_path / "idle")

    extra = await _spawn(registry, tmp_path / "extra")

    assert busy.closed == 0
    assert idle.closed == 0
    assert list(registry) == [busy.key, idle.key, extra.key]


async def test_drop_hands_the_foreground_to_the_newest_survivor(
    tmp_path: Path,
) -> None:
    registry = SlotRegistry()
    alpha = await _spawn(registry, tmp_path / "alpha")
    beta = await _spawn(registry, tmp_path / "beta")
    registry.activate(alpha)
    registry.activate(beta)

    await registry.drop(beta.key)

    assert registry.active is alpha
    assert beta.closed == 1


async def test_drop_moves_the_project_map_to_its_sibling(tmp_path: Path) -> None:
    registry = SlotRegistry()
    root = tmp_path / "repo"
    first = await _spawn(registry, root)
    second = await _spawn(registry, root)
    registry.activate(first)
    registry.activate(second)

    await registry.drop(second.key)

    assert registry.active_for(first.project_key) is first
    assert second.closed == 1

    await registry.drop(first.key)
    assert registry.active_for(first.project_key) is None


async def test_holder_matches_the_root_and_the_resolved_session(
    tmp_path: Path,
) -> None:
    registry = SlotRegistry()
    alpha = await _spawn(registry, tmp_path / "alpha")
    other = await _spawn(registry, tmp_path / "other")

    assert registry.holder(alpha.root, alpha.session_path) is alpha
    assert registry.holder(other.root, alpha.session_path) is None
    assert registry.holder(alpha.root, "missing.jsonl") is None


async def test_session_holder_can_be_narrowed_to_one_project(
    tmp_path: Path,
) -> None:
    registry = SlotRegistry()
    alpha = await _spawn(registry, tmp_path / "alpha")
    beta = await _spawn(registry, tmp_path / "beta")

    assert registry.session_holder(alpha.session_path) is alpha
    assert registry.session_holder(alpha.session_path, alpha.project_key) is alpha
    assert registry.session_holder(alpha.session_path, beta.project_key) is None
    assert registry.session_holder("not a path", alpha.project_key) is None


async def test_close_all_closes_every_slot_and_clears_the_maps(
    tmp_path: Path,
) -> None:
    registry = SlotRegistry()
    alpha = await _spawn(registry, tmp_path / "alpha")
    beta = await _spawn(registry, tmp_path / "beta")

    await registry.close_all()

    assert (alpha.closed, beta.closed) == (1, 1)
    assert len(registry) == 0
    assert registry.active is None
    assert registry.active_for(alpha.project_key) is None


async def test_touch_moves_a_slot_to_the_back_of_the_lru_order(
    tmp_path: Path,
) -> None:
    registry = SlotRegistry()
    alpha = await _spawn(registry, tmp_path / "alpha")
    beta = await _spawn(registry, tmp_path / "beta")

    registry.touch(alpha.key)

    assert list(registry) == [beta.key, alpha.key]
    assert (alpha.closed, beta.closed) == (0, 0)


async def test_a_failed_build_leaves_the_registry_untouched(tmp_path: Path) -> None:
    registry = SlotRegistry()

    async def build(_key: str) -> FakeSlot:
        raise RuntimeError("prepare failed")

    with pytest.raises(RuntimeError, match="prepare failed"):
        await registry.spawn(base="base", build=build)

    assert len(registry) == 0
