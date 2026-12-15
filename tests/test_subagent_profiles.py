from zenagent import project
from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.app_spec import ZenAppSpec
from zenagent.app.runtime.core import Runtime, RuntimeOptions
from zenagent.types import TextContent


async def test_named_subagent_profile_prompt_skills_hook_and_ceiling(app_env):
    tmp_path = app_env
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
    fake_subagent = AgentTool(
        name="subagent",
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
        extra_tools=(read_extra, write_extra, fake_subagent),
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
        assert rt.subagent_tools is not None
        subagent_tool = rt.subagent_tools.subagent
        assert "profile" in subagent_tool.parameters["properties"]

        bad = await subagent_tool.execute("c0", {"prompt": "hi", "profile": "ghost"})
        assert bad.is_error and bad.error_kind == "invalid_arguments"

        res = await subagent_tool.execute(
            "c1", {"prompt": "check ch1", "profile": "continuity_checker"}
        )
        assert not res.is_error
        assert res.details["profile_id"] == "continuity_checker"
        assert "SUB_PROMPT:continuity_checker:True" in captured_child["system"]
        assert "continuity" in captured_child["system"]
        assert "lookup_outline" in captured_child["tools"]
        assert "read_skill" in captured_child["tools"]
        assert "delete_doc" not in captured_child["tools"]
        assert "subagent" not in captured_child["tools"]

        res2 = await subagent_tool.execute(
            "c2", {"prompt": "read", "profile": "plain_reader"}
        )
        assert not res2.is_error
        assert "read_skill" not in captured_child["tools"]
        assert "continuity" not in captured_child["system"]
    finally:
        await rt.close()
        project.reset_app_dirs()


async def test_subagent_hook_model_thinking_and_anonymous_main_hook_inheritance(
    app_env,
):
    tmp_path = app_env
    from zenagent.providers.catalog import Model, ProviderConfig
    from zenagent.providers.compat import CompatFlags
    from zenagent.types import Cost

    tool_calls_run = []
    captured_child = {}

    read_extra = AgentTool(
        name="lookup_outline",
        description="Read outline",
        parameters={
            "type": "object",
            "properties": {"chapter": {"type": "string"}},
            "required": ["chapter"],
        },
        approval="read",
        execute=lambda call_id, args, *a: (
            tool_calls_run.append(args["chapter"])
            or ToolResultAgent(content=[TextContent(text=f"ok:{args['chapter']}")])
        ),
    )

    async def fake_stream(model, messages, tools, options):
        captured_child["model"] = model.id
        captured_child["thinking"] = getattr(options, "thinking", None)
        from tests.test_rpc_contract import _text_and_tool_stream

        # Ask child to invoke lookup_outline if not already tool_result
        if len(messages) <= 2:
            async for ev in _text_and_tool_stream(
                "lookup_outline", {"chapter": "ch9"}
            )(model, messages, tools, options):
                yield ev
        else:
            from tests.test_rpc_contract import _ok_stream

            async for ev in _ok_stream()(model, messages, tools, options):
                yield ev

    def main_hook(call, args):
        if args.get("chapter") == "ch9":
            return {"block": True, "reason": "main_hook_blocked"}
        return None

    def sub_hook(call, args):
        if args.get("chapter") == "ch9":
            return {"block": True, "reason": "sub_hook_blocked"}
        return None

    sub = AgentProfile(
        id="fast_checker",
        description="Fast checker",
        tools_allow=("lookup_outline",),
        extra_tools=(read_extra,),
        model_override="lingqi/fast",
        thinking_override="low",
        before_tool_call=sub_hook,
    )
    custom_provider = ProviderConfig(
        id="lingqi",
        name="Lingqi",
        base_url="https://api.lingqi.test/v1",
        api_key_env="",
        adapter="openai-completions",
        models=[
            Model(
                id="pro",
                provider="lingqi",
                api="openai-completions",
                base_url="https://api.lingqi.test/v1",
                context_window=64000,
                max_tokens=4096,
                reasoning=False,
                cost=Cost(),
                compat=CompatFlags(),
            ),
            Model(
                id="fast",
                provider="lingqi",
                api="openai-completions",
                base_url="https://api.lingqi.test/v1",
                context_window=64000,
                max_tokens=4096,
                reasoning=False,
                cost=Cost(),
                compat=CompatFlags(),
            ),
        ],
    )
    spec = ZenAppSpec(
        id="lingqi",
        name="Lingqi",
        coding_scaffolding_default=False,
        providers=(custom_provider,),
        main_profile=AgentProfile(
            tools_allow=(),
            extra_tools=(read_extra,),
            model_override="lingqi/pro",
            before_tool_call=main_hook,
        ),
        subagent_profiles=(sub,),
    )
    rt = await Runtime.bootstrap(
        RuntimeOptions(root=tmp_path, app=spec, mode="ask", coding_scaffolding=False),
        stream_fn=fake_stream,
        allow_missing_key=True,
    )
    try:
        assert rt.subagent_tools is not None
        subagent_tool = rt.subagent_tools.subagent
        res_named = await subagent_tool.execute(
            "c1", {"prompt": "check", "profile": "fast_checker"}
        )
        assert not res_named.is_error
        assert captured_child["model"] == "fast"
        assert captured_child["thinking"] == "low"
        assert tool_calls_run == []

        res_anon = await subagent_tool.execute("c2", {"prompt": "check anon"})
        assert not res_anon.is_error
        assert tool_calls_run == []
    finally:
        await rt.close()
        project.reset_app_dirs()
