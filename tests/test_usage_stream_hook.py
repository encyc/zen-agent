import pytest

from zenagent.events import Aborted, AssistantEvent
from zenagent.providers.catalog import CompatFlags, Model
from zenagent.providers.registry import safe_stream
from zenagent.providers.stream_options import StreamOptions
from zenagent.types import AssistantMessage, Cost, Usage
from zenagent.usage_hook import clear_usage_sinks, register_usage_sink, usage_scope


@pytest.fixture(autouse=True)
def _clean():
    clear_usage_sinks()
    yield
    clear_usage_sinks()

def _model():
    # Pre-flight ruling: the catalog Model has no `name` field and requires
    # reasoning/cost/compat; assertions below are unchanged from the plan.
    return Model(
        id="demo-model", provider="openai", api="openai-completions",
        base_url="http://x", context_window=8192, max_tokens=1024,
        reasoning=False, cost=Cost(), compat=CompatFlags(),
    )

@pytest.mark.asyncio
async def test_safe_stream_emits_once_on_done_with_scope():
    seen = []
    register_usage_sink(seen.append)

    async def fake_stream(model, messages, tools, options):
        msg = AssistantMessage(content=[], provider=model.provider, model=model.id, usage=Usage(input=100, output=40), stop_reason="stop", timestamp=1_700_000_000_000)
        yield AssistantEvent(type="done", partial=msg, reason="stop")

    with usage_scope(source="compact", user_id="u9"):
        events = [e async for e in safe_stream(fake_stream, _model(), [], [], StreamOptions(session_id="sess-1"))]

    assert len(events) == 1
    assert len(seen) == 1
    assert seen[0].source == "compact"
    assert seen[0].session_id == "sess-1"
    assert seen[0].tags["user_id"] == "u9"
    assert seen[0].input == 100 and seen[0].output == 40

@pytest.mark.asyncio
async def test_safe_stream_skips_zero_token_exception_but_records_partial_abort():
    seen = []
    register_usage_sink(seen.append)

    async def boom_stream(model, messages, tools, options):
        raise ConnectionError("reset")
        yield  # pragma: no cover

    async def partial_abort_stream(model, messages, tools, options):
        msg = AssistantMessage(content=[], provider=model.provider, model=model.id, usage=Usage(input=50, output=10), stop_reason="pending", timestamp=1_700_000_000_000)
        yield AssistantEvent(type="text_delta", partial=msg, delta="hi")
        raise Aborted("cancelled")

    _ = [e async for e in safe_stream(boom_stream, _model(), [], [], StreamOptions())]
    _ = [e async for e in safe_stream(partial_abort_stream, _model(), [], [], StreamOptions())]
    assert len(seen) == 1
    assert seen[0].stop_reason == "aborted"
    assert seen[0].input == 50
