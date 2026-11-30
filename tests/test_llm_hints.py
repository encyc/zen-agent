"""Model-compressed skill hints: the cache, the cleaning, the fallback order."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from zenagent.llm_hints import (
    HintCache,
    cache_path,
    clean_hint,
    hint_for,
)
from zenagent.skills import Skill, routing_hint


def skill(description: str = "Do a thing. Use when X.", name: str = "one") -> Skill:
    return Skill(
        name=name,
        description=description,
        path=Path("/repo/.zenagent/skills/one/SKILL.md"),
        body="BODY",
    )


def test_clean_hint_takes_one_line_and_drops_labels():
    assert clean_hint('Hint: writes tests first\nmore text', 90) == "writes tests first"
    assert clean_hint("「先写测试」", 90) == "先写测试"
    assert clean_hint("   ", 90) == ""
    assert clean_hint("no trailing period.", 90) == "no trailing period"


def test_clean_hint_is_capped_at_a_word_boundary():
    hint = clean_hint("word " * 40, 30)
    assert len(hint) <= 31
    assert hint.endswith("…")


def test_cache_round_trips_through_the_file(tmp_path):
    path = tmp_path / "hints.json"
    first = HintCache(path)
    first.store("Do a thing.", 90, "model says this")
    assert path.is_file()

    second = HintCache(path)
    assert second.get("Do a thing.", 90) == "model says this"
    # The limit is part of the key: a different budget is a different hint.
    assert second.get("Do a thing.", 70) == ""


def test_a_corrupt_cache_reads_as_empty_and_is_rewritten(tmp_path):
    path = tmp_path / "hints.json"
    path.write_text("{not json", encoding="utf-8")
    cache = HintCache(path)
    assert cache.get("x", 90) == ""
    cache.store("x", 90, "fresh")
    assert json.loads(path.read_text(encoding="utf-8"))["hints"]


def test_prune_drops_descriptions_that_are_gone(tmp_path):
    path = tmp_path / "hints.json"
    cache = HintCache(path)
    cache.store("kept", 90, "a")
    cache.store("gone", 90, "b")
    cache.prune({cache_key("kept", 90)})
    assert cache.get("kept", 90) == "a"
    assert cache.get("gone", 90) == ""


def cache_key(description: str, limit: int) -> str:
    from zenagent.llm_hints import _fingerprint

    return _fingerprint(description, limit)


def test_hint_for_prefers_the_model_and_falls_back_to_the_preview(tmp_path):
    cache = HintCache(tmp_path / "hints.json")
    target = skill()
    assert hint_for(target, cache, 90) == routing_hint(target.description, 90)

    cache.store(target.description, 90, "compressed")
    assert hint_for(target, cache, 90) == "compressed"
    # Without a cache the preview is all there is.
    assert hint_for(target, None, 90) == routing_hint(target.description, 90)


def test_cache_path_defaults_to_the_zen_home(monkeypatch, tmp_path):
    monkeypatch.setattr("zenagent.project.zenagent_home", lambda: tmp_path)
    assert cache_path() == tmp_path / "skill-hints.json"


def test_schedule_records_inflight_so_a_second_call_is_a_no_op(tmp_path):
    """Two session starts must not queue the same compression twice."""

    class FakeRuntime:
        agent = None

    cache = HintCache(tmp_path / "hints.json")
    skills = [skill("Do a thing. Use when X.")]

    async def run() -> None:
        # ``_compress`` reaches for the provider; the fake runtime has none, so
        # it fails and returns "" -- the point here is only the bookkeeping.
        first = cache.schedule(FakeRuntime(), skills, 90)  # type: ignore[arg-type]
        second = cache.schedule(FakeRuntime(), skills, 90)  # type: ignore[arg-type]
        assert first == 1
        assert second == 0
        await cache.finish()

    asyncio.run(run())
    assert cache.get(skills[0].description, 90) == ""


def test_scheduling_without_a_running_loop_is_a_no_op_not_a_crash(tmp_path):
    """``recompose`` is synchronous; no loop must not raise out of a prompt."""

    class FakeRuntime:
        agent = None

    cache = HintCache(tmp_path / "hints.json")
    skills = [skill("Do a thing. Use when X.")]
    # No asyncio.run anywhere in this test: exactly the sync caller's situation.
    assert cache.schedule(FakeRuntime(), skills, 90) == 0  # type: ignore[arg-type]
    # Nothing was claimed, so an async caller still gets its turn.
    assert cache._inflight == set()


def test_a_failed_compression_is_not_retried_on_every_prompt(tmp_path):
    """A dead provider must cost one round of calls per process, not per prompt."""

    class FakeRuntime:
        agent = None

    cache = HintCache(tmp_path / "hints.json")
    skills = [skill("Do a thing. Use when X.")]

    async def run() -> list[int]:
        counts = []
        for _ in range(3):
            counts.append(
                cache.schedule(FakeRuntime(), skills, 90)  # type: ignore[arg-type]
            )
            await cache.finish()
        return counts

    # The fake runtime has no agent, so every compression fails.
    assert asyncio.run(run()) == [1, 0, 0]
    assert cache.get(skills[0].description, 90) == ""


def test_a_new_description_is_still_scheduled_after_a_failure(tmp_path):
    """The failure memo is keyed by content, so editing a skill retries it."""

    class FakeRuntime:
        agent = None

    cache = HintCache(tmp_path / "hints.json")
    original = skill("Original text. Use when X.")
    edited = skill("Edited text. Use when X.")

    async def run() -> list[int]:
        first = cache.schedule(FakeRuntime(), [original], 90)  # type: ignore[arg-type]
        await cache.finish()
        again = cache.schedule(FakeRuntime(), [original], 90)  # type: ignore[arg-type]
        await cache.finish()
        changed = cache.schedule(FakeRuntime(), [edited], 90)  # type: ignore[arg-type]
        await cache.finish()
        return [first, again, changed]

    assert asyncio.run(run()) == [1, 0, 1]
