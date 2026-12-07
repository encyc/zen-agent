from zenagent import project
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.app.agent_profile import AgentProfile
from zenagent.app.app_spec import ZenAppSpec
from zenagent.app.runtime import Runtime, RuntimeOptions
from zenagent.types import TextContent


async def test_named_subagent_profile_prompt_skills_hook_and_ceiling(tmp_path):
    skill_dir = tmp_path / "skills" / "continuity"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: continuity\ndescription: Check plot holes\n---\nCheck.",
        encoding="utf-8",
    )

    write_extra = AgentTool(
        name="delete_doc",
        description="Delete doc",
        parameters={"type": "object", "properties": {}},
        approval="write",
        execute=lambda *a: ToolResultAgent(content=[TextContent(text="deleted")]),
    )
    fake_task = AgentTool(
        name="task",
        description="Forbidden recursion",
        parameters={"type": "object", "properties": {}},
        approval="read",
        execute=lambda *a: ToolResultAgent(content=[TextContent(text="nope")]),
    )
    read_extra = AgentTool(
        name="lookup_outline",
        description="Read outline",
        parameters={"type": "object", "properties": {}},
        approval="read",
        execute=lambda *a: ToolResultAgent(content=[TextContent(text="outline-ok")]),
    )

    captured_child = {}

    async def fake_stream(model, messages, tools, options):
        captured_child["system"] = messages[0].content
        captured_child["tools"] = [t.name for t in tools]
        from tests.test_rpc_contract import _ok_stream

        async for ev in _ok_stream()(model, messages, tools, options):
            yield ev

    sub = AgentProfile(
        id="continuity_checker",
        description="Checks story continuity",
        tools_allow=("read_skill",),
        extra_tools=(read_extra, write_extra, fake_task),
        system_prompt_builder=lambda ctx: f"SUB_PROMPT:{ctx.profile_id}:{ctx.is_subagent}",
        skill_filter=lambda s: s.name == "continuity",
    )
    restricted_no_skill = AgentProfile(
        id="plain_reader",
        description="Read only without skills",
        tools_allow=("lookup_outline",),
        extra_tools=(read_extra,),
    )
    spec = ZenAppSpec(
        id="lingqi",
        name="Lingqi",
        coding_scaffolding_default=False,
        include_shared_agent_skills=False,
        skill_roots=(tmp_path / "skills",),
        subagent_profiles=(sub, restricted_no_skill),
    )
    rt = await Runtime.bootstrap(
        RuntimeOptions(root=tmp_path, app=spec, mode="ask", coding_scaffolding=False),
        stream_fn=fake_stream,
        allow_missing_key=True,
    )
    try:
        assert rt.task_tool is not None
        assert "profile" in rt.task_tool.parameters["properties"]

        bad = await rt.task_tool.execute("c0", {"prompt": "hi", "profile": "ghost"})
        assert bad.is_error and bad.error_kind == "invalid_arguments"

        res = await rt.task_tool.execute(
            "c1", {"prompt": "check ch1", "profile": "continuity_checker"}
        )
        assert not res.is_error
        assert res.details["profile"] == "continuity_checker"
        assert "SUB_PROMPT:continuity_checker:True" in captured_child["system"]
        assert "continuity" in captured_child["system"]
        assert "lookup_outline" in captured_child["tools"]
        assert "read_skill" in captured_child["tools"]
        assert "delete_doc" not in captured_child["tools"]
        assert "task" not in captured_child["tools"]

        res2 = await rt.task_tool.execute(
            "c2", {"prompt": "read", "profile": "plain_reader"}
        )
        assert not res2.is_error
        assert "read_skill" not in captured_child["tools"]
        assert "continuity" not in captured_child["system"]
    finally:
        await rt.close()
        project.reset_app_dirs()
