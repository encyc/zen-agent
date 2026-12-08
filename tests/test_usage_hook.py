import asyncio

import pytest

from zenagent.types import AssistantMessage, Cost, Usage
from zenagent.usage_hook import (
    UsageRecord,
    clear_usage_sinks,
    emit_usage,
    register_usage_sink,
    usage_scope,
)


@pytest.fixture(autouse=True)
def _clean_sinks():
    clear_usage_sinks()
    yield
    clear_usage_sinks()

def _msg(input_t=10, output_t=5, stop_reason="stop", cost=0.01):
    return AssistantMessage(
        content=[],
        provider="openai",
        model="gpt-4o",
        usage=Usage(input=input_t, output=output_t, cost=Cost(total=cost)),
        stop_reason=stop_reason,
        timestamp=1_700_000_000_000,
    )

@pytest.mark.asyncio
async def test_scope_nesting_and_concurrent_isolation():
    seen: list[UsageRecord] = []
    register_usage_sink(seen.append)

    async def worker(uid: str):
        with usage_scope(source="agent", user_id=uid, project="p1"):
            await asyncio.sleep(0.01)
            with usage_scope(source="subagent", step="2"):
                await emit_usage(_msg(), session_id=f"s-{uid}")

    await asyncio.gather(worker("u1"), worker("u2"))
    by_user = {r.tags["user_id"]: r for r in seen}
    assert set(by_user) == {"u1", "u2"}
    assert by_user["u1"].source == "subagent"
    assert by_user["u1"].tags == {"user_id": "u1", "project": "p1", "step": "2"}
    assert by_user["u2"].session_id == "s-u2"

@pytest.mark.asyncio
async def test_sink_exception_is_isolated_and_async_sink_runs():
    seen: list[UsageRecord] = []

    def bad_sink(_r: UsageRecord) -> None:
        raise RuntimeError("boom")

    async def good_sink(r: UsageRecord) -> None:
        await asyncio.sleep(0)
        seen.append(r)

    unreg = register_usage_sink(bad_sink)
    register_usage_sink(good_sink)
    emitted = await emit_usage(_msg())
    assert emitted is True
    assert len(seen) == 1
    unreg()

@pytest.mark.asyncio
async def test_zero_token_error_is_skipped_but_partial_error_is_emitted():
    seen: list[UsageRecord] = []
    register_usage_sink(seen.append)
    assert await emit_usage(_msg(input_t=0, output_t=0, stop_reason="error", cost=0.0)) is False
    assert await emit_usage(_msg(input_t=12, output_t=0, stop_reason="aborted", cost=0.0)) is True
    assert len(seen) == 1

@pytest.mark.asyncio
async def test_emit_usage_isolates_record_construction():
    """A malformed message (downstream SDKs build AssistantMessage by hand)
    must degrade to 'not emitted', never escape into safe_stream."""
    seen: list[UsageRecord] = []
    register_usage_sink(seen.append)
    msg = _msg()
    msg.usage = None  # type: ignore[assignment]
    assert await emit_usage(msg) is False
    assert seen == []
