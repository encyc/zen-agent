"""Tests for background memory consolidation."""

from zenagent.agent.memory_store import MemoryStore
from zenagent.app.sessions.memory_consolidate import apply_candidates, parse_candidates


def test_apply_candidates_adds_and_updates_but_refuses_delete(tmp_path):
    store = MemoryStore(tmp_path)
    existing = store.write_entry(title="旧", body="旧正文", source="agent")
    applied = apply_candidates(
        store,
        [
            {"op": "add", "title": "新坑", "body": "原因", "reason": "本轮总结"},
            {
                "op": "update",
                "id": existing.id,
                "title": "旧",
                "body": "新正文",
                "reason": "补充",
            },
            {"op": "delete", "id": existing.id},
            {"op": "add", "title": "", "body": "无标题"},
            {"op": "update", "id": "zzzz", "body": "不存在"},
        ],
        session="sess-1",
    )
    assert len(applied) == 2
    assert store.read_entry(existing.id).body == "新正文"
    events = store.read_journal()[-2:]
    assert [event["session"] for event in events] == ["sess-1", "sess-1"]


def test_parse_candidates_rejects_non_json_and_keeps_a_bounded_list():
    assert parse_candidates("not json at all") == []
    assert parse_candidates(
        '```json\n[{"op":"add","title":"t","body":"b"}]\n```'
    ) == [{"op": "add", "title": "t", "body": "b"}]
    many = "[" + ",".join(['{"op":"add","title":"t","body":"b"}'] * 20) + "]"
    assert len(parse_candidates(many)) == 8


def test_gate_requires_three_tool_turns_or_an_explicit_remember():
    from zenagent.app.sessions.memory_consolidate import MemoryConsolidator
    from zenagent.types import AssistantMessage, TextContent, ToolCall, UserMessage

    def turn(name="grep"):
        return AssistantMessage(
            content=[ToolCall(id="c", name=name, arguments={})],
            provider="p", model="m", usage=None, stop_reason="tool_use",
            timestamp=0,
        )

    chat = [UserMessage(content="hi", timestamp=0), AssistantMessage(
        content=[TextContent(text="hello")], provider="p", model="m", usage=None,
        stop_reason="stop", timestamp=0,
    )]
    assert MemoryConsolidator._gated(chat) is False
    assert MemoryConsolidator._gated([UserMessage(content="hi", timestamp=0), *[turn() for _ in range(3)]]) is True
    assert MemoryConsolidator._gated([UserMessage(content="/remember 这个坑", timestamp=0)]) is True


async def test_consolidator_is_killable_by_pref(runtime_factory, app_env, tmp_path, monkeypatch):
    from zenagent import settings
    from zenagent.app.sessions.memory_consolidate import attach_consolidator

    monkeypatch.chdir(tmp_path)
    runtime = await runtime_factory(memory=True)
    consolidator = attach_consolidator(runtime)
    settings.set_pref("memory_consolidate", False)
    try:
        consolidator(_agent_end_event())
        assert not consolidator._tasks
    finally:
        settings.set_pref("memory_consolidate", None)
        await consolidator.finish()


def _agent_end_event():
    from zenagent.events import AgentEvent

    return AgentEvent(type="agent_end")
