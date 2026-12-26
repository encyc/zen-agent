"""MCP tools enter the prompt with their contract, not their manual.

A busy server (DingTalk: ~40 tools, each carrying paragraphs of Chinese doc
prose in the description *and* in every property description) cost ~25k
tokens per request before this — 77% of zen's whole prompt. Slimming keeps
every structural key the model needs to call the tool correctly.
"""

from __future__ import annotations

import json

from zenagent.mcp.slim import slim_description, slim_schema


def _huge_schema() -> dict:
    return {
        "type": "object",
        "description": "顶层说明。后面还有一页细则。" + "细则" * 800,
        "required": ["nodeId"],
        "properties": {
            "nodeId": {"type": "string", "description": "节点标识，取自 list_nodes。" + "细则" * 800},
            "mode": {
                "type": "string",
                "enum": ["overwrite", "append"],
                "default": "overwrite",
                "description": "更新模式，overwrite 或 append。" + "细则" * 800,
            },
        },
        "$defs": {
            "x": {
                "type": "object",
                "properties": {"a": {"type": "string", "description": "参数说明。" + "长" * 500}},
            }
        },
    }


def test_slim_description_caps_and_keeps_first_sentence() -> None:
    assert slim_description("第一句。第二句" + "长" * 500) == "第一句。"
    assert len(slim_description("x" * 400, limit=140)) == 140


def test_slim_schema_keeps_contract_and_caps_prose() -> None:
    orig = _huge_schema()
    before = json.dumps(orig, sort_keys=True)
    slim = slim_schema(orig)
    assert json.dumps(orig, sort_keys=True) == before  # never mutated in place
    assert slim["required"] == ["nodeId"]
    assert set(slim["properties"]) == {"nodeId", "mode"}
    assert slim["properties"]["mode"]["enum"] == ["overwrite", "append"]
    assert slim["properties"]["mode"]["type"] == "string"
    assert slim["properties"]["mode"]["default"] == "overwrite"
    assert len(slim["description"]) <= 160
    assert len(slim["properties"]["nodeId"]["description"]) <= 160


def test_slim_schema_reaches_defs() -> None:
    slim = slim_schema(_huge_schema())
    inner = slim["$defs"]["x"]["properties"]["a"]["description"]
    assert len(inner) <= 160


def test_slim_schema_total_size_drops_by_an_order_of_magnitude() -> None:
    before = len(json.dumps(_huge_schema(), ensure_ascii=False))
    after = len(json.dumps(slim_schema(_huge_schema()), ensure_ascii=False))
    assert after * 5 < before


def test_slim_schema_survives_examples_and_lists() -> None:
    schema = {
        "type": "object",
        "properties": {
            "a": {"examples": ["x" * 300], "description": "长" * 300},
            "anyOf": [{"type": "string", "description": "长" * 300}],
        },
        "items": {"type": "string", "description": "长" * 300},
    }
    slim = slim_schema(schema)
    assert "examples" not in slim["properties"]["a"]
    assert len(slim["properties"]["a"]["description"]) <= 160
    assert len(slim["properties"]["anyOf"][0]["description"]) <= 160
    assert len(slim["items"]["description"]) <= 160


def test_slim_schema_preserves_property_and_def_names_matching_drop_keys() -> None:
    schema = {
        "type": "object",
        "required": ["example", "examples"],
        "properties": {
            "example": {
                "type": "string",
                "description": "第一句。" + "长" * 300,
                "examples": ["should-drop"],
            },
            "examples": {
                "type": "array",
                "example": "should-drop-too",
                "items": {"type": "string"},
            },
            "description": {"type": "string", "description": "字段本身叫 description。"},
            "title": {"type": "string"},
        },
        "$defs": {
            "example": {
                "type": "object",
                "properties": {"v": {"type": "string"}},
            }
        },
    }
    slim = slim_schema(schema)
    assert set(slim["properties"]) == {"example", "examples", "description", "title"}
    assert "examples" not in slim["properties"]["example"]
    assert "example" not in slim["properties"]["examples"]
    assert len(slim["properties"]["example"]["description"]) <= 160
    assert slim["properties"]["description"]["type"] == "string"
    assert slim["properties"]["title"]["type"] == "string"
    assert "example" in slim["$defs"]


def test_slim_schema_preserves_literal_defaults_and_const_verbatim() -> None:
    long_text = "第一句。第二句。" + "长" * 300
    default_obj = {
        "description": long_text,
        "title": long_text,
        "example": "keep-me",
        "examples": ["keep-me-too"],
    }
    const_obj = {"description": long_text, "example": 123}
    schema = {
        "type": "object",
        "properties": {
            "cfg": {
                "type": "object",
                "default": default_obj,
                "const": const_obj,
                "description": long_text,
            }
        },
    }
    slim = slim_schema(schema)
    assert slim["properties"]["cfg"]["default"] == default_obj
    assert slim["properties"]["cfg"]["const"] == const_obj
    assert len(slim["properties"]["cfg"]["description"]) <= 160


def test_slim_schema_handles_circular_references() -> None:
    schema: dict = {"type": "object", "properties": {}}
    schema["properties"]["self"] = schema
    slim = slim_schema(schema)
    assert slim["properties"]["self"] == {}
