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


def test_parse_candidates_salvages_whole_entries_from_a_truncated_reply():
    """A reply cut at the token cap still yields the entries that completed."""
    truncated = (
        '[{"op":"add","title":"甲","body":"一"},'
        '{"op":"update","id":"abcd","title":"乙","body":"二"},'
        '{"op":"add","title":"丙","body":"写到一半被截'
    )
    rescued = parse_candidates(truncated)
    assert [item["title"] for item in rescued] == ["甲", "乙"]
    assert all(item["op"] in ("add", "update") for item in rescued)


def test_parse_candidates_does_not_salvage_a_broken_tail_inside_an_object():
    """An unterminated object never becomes a candidate with a half body."""
    assert parse_candidates(
        '[{"op":"add","title":"甲","body":"一"},{"op":"add","title":"乙","body":"半'
    ) == [{"op": "add", "title": "甲", "body": "一"}]


def test_parse_candidates_ignores_a_leading_explanation_before_the_array():
    assert parse_candidates(
        '候选条目：\n[{"op":"add","title":"t","body":"b"}]'
    ) == [{"op": "add", "title": "t", "body": "b"}]


def test_gate_requires_three_tool_turns_or_an_explicit_remember():
    from zenagent.app.sessions.memory_consolidate import MemoryConsolidator
    from zenagent.types import AssistantMessage, TextContent, ToolCall, UserMessage

    def turn(name="grep"):
        return AssistantMessage(
            content=[ToolCall(id="c", name=name, arguments={})],
            provider="p",
            model="m",
            usage=None,
            stop_reason="tool_use",
            timestamp=0,
        )

    chat = [
        UserMessage(content="hi", timestamp=0),
        AssistantMessage(
            content=[TextContent(text="hello")],
            provider="p",
            model="m",
            usage=None,
            stop_reason="stop",
            timestamp=0,
        ),
    ]
    assert MemoryConsolidator._gated(chat) is False
    assert (
        MemoryConsolidator._gated(
            [UserMessage(content="hi", timestamp=0), *[turn() for _ in range(3)]]
        )
        is True
    )
    assert (
        MemoryConsolidator._gated(
            [UserMessage(content="/remember 这个坑", timestamp=0)]
        )
        is True
    )


def test_gate_sees_only_the_run_s_own_messages_not_the_whole_session():
    """A long session must not re-fire consolidation on every later turn."""
    from zenagent.app.sessions.memory_consolidate import MemoryConsolidator
    from zenagent.types import AssistantMessage, ToolCall, UserMessage

    def turn():
        return AssistantMessage(
            content=[ToolCall(id="c", name="bash", arguments={})],
            provider="p",
            model="m",
            usage=None,
            stop_reason="tool_use",
            timestamp=0,
        )

    earlier = [UserMessage(content="旧", timestamp=0), *[turn() for _ in range(3)]]
    assert MemoryConsolidator._gated(earlier) is True
    # This run carried one message: an answer to a plain question.
    this_run = [UserMessage(content="今天几号", timestamp=0)]
    assert MemoryConsolidator._gated(this_run) is False


async def test_consolidator_fires_once_per_run_and_not_without_work(
    runtime_factory, app_env, tmp_path, monkeypatch
):
    """The listener gates on this run's messages (agent_end.new_messages)."""
    from zenagent import settings
    from zenagent.app.sessions.memory_consolidate import attach_consolidator
    from zenagent.events import AgentEvent
    from zenagent.types import AssistantMessage, ToolCall, UserMessage

    monkeypatch.chdir(tmp_path)
    runtime = await runtime_factory(memory=True)
    consolidator = attach_consolidator(runtime)
    fired: list[list] = []

    async def fake_run_once(messages):
        fired.append(messages)
        return []

    monkeypatch.setattr(consolidator, "run_once", fake_run_once)
    settings.set_pref("memory_consolidate", False)
    try:
        quiet = AgentEvent(
            type="agent_end", new_messages=[UserMessage(content="hi", timestamp=0)]
        )
        consolidator(quiet)
        assert not consolidator._tasks  # pref off: nothing scheduled

        settings.set_pref("memory_consolidate", None)
        consolidator(quiet)  # one plain user message: the gate keeps it quiet
        assert not consolidator._tasks

        work = [
            UserMessage(content="hi", timestamp=0),
            *[
                AssistantMessage(
                    content=[ToolCall(id=f"c{i}", name="bash", arguments={})],
                    provider="p",
                    model="m",
                    usage=None,
                    stop_reason="tool_use",
                    timestamp=0,
                )
                for i in range(3)
            ],
        ]
        consolidator(AgentEvent(type="agent_end", new_messages=work))
        assert len(consolidator._tasks) == 1
    finally:
        settings.set_pref("memory_consolidate", None)
        await consolidator.finish()


def test_truncation_with_no_complete_entry_yields_nothing_not_junk():
    assert parse_candidates('[{"op":"add","title":"甲","bod') == []
