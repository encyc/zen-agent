"""Pure projections from ZenAgent events/results to ACP update shapes."""

from zenagent.agent.protocol import ToolResultAgent
from zenagent.cli.acp.mapper import (
    content_blocks,
    plan_update,
    stop_reason,
    tool_kind,
    tool_locations,
    tool_title,
)
from zenagent.types import ImageContent, TextContent


def test_kind_table():
    assert tool_kind("read_file") == "read"
    assert tool_kind("write_file") == "edit"
    assert tool_kind("edit_file") == "edit"
    assert tool_kind("bash") == "execute"
    assert tool_kind("grep") == "search"
    assert tool_kind("glob") == "search"
    assert tool_kind("web_search") == "fetch"
    assert tool_kind("fetch") == "fetch"
    assert tool_kind("todo") == "think"
    assert tool_kind("subagent") == "other"
    assert tool_kind("subagent_control") == "other"
    assert tool_kind("unknown") == "other"


def test_titles_prefer_the_operand():
    assert tool_title("bash", {"command": "pytest -q"}) == "pytest -q"
    assert tool_title("write_file", {"path": "src/a.py"}) == "write_file src/a.py"
    assert tool_title("read_file", {"path": "src/a.py"}) == "read_file src/a.py"


def test_locations_are_absolute_and_only_for_path_tools(tmp_path):
    locations = tool_locations("write_file", {"path": "a.txt"}, tmp_path)
    assert locations == [{"path": str((tmp_path / "a.txt").resolve())}]
    assert tool_locations("bash", {"command": "ls"}, tmp_path) == []


def test_content_blocks_text_and_image():
    result = ToolResultAgent(
        content=[
            TextContent(text="hello"),
            ImageContent(data="abc", mime_type="image/png"),
        ]
    )
    blocks = content_blocks(result)
    assert blocks[0]["content"] == {"type": "text", "text": "hello"}
    assert blocks[1]["content"]["type"] == "image"
    assert blocks[1]["content"]["mimeType"] == "image/png"


def test_plan_update_flattens_phases():
    result = ToolResultAgent(
        content=[],
        details={
            "phases": [
                {
                    "name": "A",
                    "tasks": [
                        {"content": "one", "status": "completed"},
                        {"content": "two", "status": "in_progress"},
                    ],
                }
            ]
        },
    )
    update = plan_update(result)
    assert update is not None
    assert update["sessionUpdate"] == "plan"
    assert update["entries"] == [
        {"content": "one", "priority": "medium", "status": "completed"},
        {"content": "two", "priority": "medium", "status": "in_progress"},
    ]


def test_stop_reasons():
    assert stop_reason("stop") == "end_turn"
    assert stop_reason("length") == "max_tokens"
    assert stop_reason("aborted") == "cancelled"
    assert stop_reason("loop_detected") == "end_turn"
    # A failed run is not a content-policy refusal: ACP has no "error" stop
    # reason, and claiming "refusal" makes clients print "violates content
    # policy" for a 402 or a timeout. The turn ended, and the error is told
    # to the reader as a message chunk.
    assert stop_reason("error") == "end_turn"
    assert stop_reason(None) == "end_turn"
