import asyncio

from zenagent import project
from zenagent.app.commands.types import CommandResult
from zenagent.app.permissions import compose_before_tool_call
from zenagent.app.runtime.agent_profile import AgentProfile, PromptBuildContext
from zenagent.app.runtime.app_spec import AppCommandSpec, ZenAppSpec
from zenagent.app.runtime.bootstrap import prepare
from zenagent.app.runtime.core import RuntimeOptions
from zenagent.app.runtime.skills_recompose import all_session_skills
from zenagent.types import ToolCall


def test_compose_before_tool_call_blocks_and_rewrites_args():
    seen = []

    async def first(call, args, tool):
        seen.append(("first", dict(args)))
        return {"args": {**args, "x": args["x"] + 1}}

    def second(call, args):
        seen.append(("second", dict(args)))
        if args["x"] > 10:
            return {"block": True, "reason": "too large"}
        return {"args": {**args, "tag": "ok"}}

    chained = compose_before_tool_call(first, second)
    assert chained is not None
    call = ToolCall(id="c1", name="demo", arguments={"x": 1})
    res_ok = asyncio.run(chained(call, {"x": 1}, None, None))
    assert res_ok == {"args": {"x": 2, "tag": "ok"}}
    res_block = asyncio.run(chained(call, {"x": 10}, None, None))
    assert res_block == {"block": True, "reason": "too large"}


async def test_prompt_builder_keeps_skills_and_updates_on_mode_switch_without_coding_notes(
    tmp_path,
):
    skill_dir = tmp_path / "app_skills" / "plot-craft"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: plot-craft\ndescription: Story outline craft\n---\nPlot rules.",
        encoding="utf-8",
    )
    hidden_dir = tmp_path / "app_skills" / "sub-only"
    hidden_dir.mkdir(parents=True)
    (hidden_dir / "SKILL.md").write_text(
        "---\nname: sub-only\ndescription: Only for subagent\n---\nSecret.",
        encoding="utf-8",
    )

    def build_base(ctx: PromptBuildContext) -> str:
        return f"NOVEL_BASE mode={ctx.mode} tools={','.join(ctx.tool_names)}"

    profile = AgentProfile(
        id="novelist",
        tools_allow=("read_skill",),
        system_prompt_builder=build_base,
        skill_filter=lambda s: s.name == "plot-craft",
    )

    async def cmd_outline(services, arg: str) -> CommandResult:
        return CommandResult(message=f"outline:{arg}")

    spec = ZenAppSpec(
        id="novel-test",
        name="Novel",
        include_shared_agent_skills=False,
        main_profile=profile,
        skill_roots=(tmp_path / "app_skills",),
        commands=(
            AppCommandSpec(name="outline", description="Show outline", handler=cmd_outline),
        ),
    )
    prepared = await prepare(
        RuntimeOptions(root=tmp_path, app=spec),
        stream_fn=lambda *a, **kw: None,
        allow_missing_key=True,
    )
    try:
        rt = prepared.runtime
        assert "NOVEL_BASE mode=ask" in rt.agent.system_prompt
        assert "plot-craft" in rt.agent.system_prompt
        assert "sub-only" not in rt.agent.system_prompt
        assert {s.name for s in all_session_skills(rt)} >= {"plot-craft", "sub-only"}
        rt.set_mode("plan")
        assert "NOVEL_BASE mode=plan" in rt.agent.system_prompt
        assert "PLAN MODE: you are in read-only plan mode" not in rt.agent.system_prompt
        rt.refresh_skills()
        assert [s.name for s in rt.skills] == ["plot-craft"]
        res = await prepared.commands.dispatch("outline", "ch1")
        assert res.message == "outline:ch1"
    finally:
        await prepared.runtime.close()
        project.reset_app_dirs()


async def test_broker_and_downstream_hook_chain_revalidate_and_coding_scaffolding_default(
    tmp_path,
):
    from zenagent.agent.protocol import AgentTool, ToolResultAgent
    from zenagent.agent.tool_exec import execute_tool
    from zenagent.types import TextContent

    executed_calls = []

    async def write_note(call_id, args, *rest):
        executed_calls.append(dict(args))
        return ToolResultAgent(content=[TextContent(text=f"wrote:{args['count']}")])

    note_tool = AgentTool(
        name="write_note",
        description="Write a numbered note",
        parameters={
            "type": "object",
            "properties": {
                "count": {"type": "integer"},
                "path": {"type": "string"},
            },
            "required": ["count", "path"],
        },
        approval="read",
        execute=write_note,
    )

    def downstream_hook(call, args):
        if args.get("path") == "blocked.txt":
            return {"block": True, "reason": "blocked by app policy"}
        if args.get("path") == "badtype.txt":
            return {"args": {**args, "count": "not_an_int"}}
        return {"args": {**args, "count": args["count"] + 10}}

    spec = ZenAppSpec(
        id="lingqi",
        name="Lingqi",
        coding_scaffolding_default=False,
        main_profile=AgentProfile(
            tools_allow=(),
            extra_tools=(note_tool,),
            before_tool_call=downstream_hook,
        ),
    )
    prepared = await prepare(
        RuntimeOptions(root=tmp_path, app=spec, mode="ask"),
        stream_fn=lambda *a, **kw: None,
        allow_missing_key=True,
    )
    try:
        rt = prepared.runtime
        # Important 4: RuntimeOptions.coding_scaffolding=None falls back to app.coding_scaffolding_default
        assert rt.subagent_tools is None

        ok_out = await execute_tool(
            ToolCall(id="t1", name="write_note", arguments={"count": 5, "path": "ok.txt"}),
            rt.agent,
            None,
        )
        assert not ok_out.result.is_error
        assert executed_calls == [{"count": 15, "path": "ok.txt"}]

        bad_out = await execute_tool(
            ToolCall(
                id="t2",
                name="write_note",
                arguments={"count": 5, "path": "badtype.txt"},
            ),
            rt.agent,
            None,
        )
        assert bad_out.result.is_error
        assert bad_out.result.error_kind == "invalid_arguments"

        blk_out = await execute_tool(
            ToolCall(
                id="t3",
                name="write_note",
                arguments={"count": 5, "path": "blocked.txt"},
            ),
            rt.agent,
            None,
        )
        assert blk_out.result.is_error
        assert "blocked by app policy" in blk_out.result.content[0].text
        assert len(executed_calls) == 1
    finally:
        await prepared.runtime.close()
        project.reset_app_dirs()


async def test_subagent_compactor_factory_passes_compact_threshold(tmp_path, monkeypatch):
    from dataclasses import replace

    from zenagent.app.runtime import assembly as runtime_assembly
    from zenagent.subagent import tools as subagent_tools_mod
    from zenagent.types import TextContent, UserMessage

    captured: dict[str, object] = {}

    async def fake_compact_in_memory(messages, usage, **kwargs):
        captured["threshold"] = kwargs.get("threshold")

    monkeypatch.setattr(runtime_assembly, "compact_messages_in_memory", fake_compact_in_memory)

    prepared = await prepare(
        RuntimeOptions(root=tmp_path),
        stream_fn=lambda *a, **kw: None,
        allow_missing_key=True,
    )
    try:
        rt = prepared.runtime
        custom_limits = replace(rt.limits, compact_threshold=0.42)
        monkeypatch.setattr(type(rt), "limits", property(lambda _self: custom_limits))

        orig_build = subagent_tools_mod.build_subagent_tools
        factory_holder: dict[str, object] = {}

        def spy_build(**kwargs):
            factory_holder["compactor_factory"] = kwargs["compactor_factory"]
            return orig_build(**kwargs)

        monkeypatch.setattr(runtime_assembly, "build_subagent_tools", spy_build)
        runtime_assembly._build_subagent_tools(
            rt,
            lambda *a, **kw: None,
            prepared.broker.gate,
        )
        cf = factory_holder["compactor_factory"]
        compact_fn = cf(rt.agent.model, "k")
        assert compact_fn is not None
        await compact_fn([UserMessage(content=[TextContent(text="hi")], timestamp=1)], None)
        assert captured["threshold"] == 0.42
    finally:
        await prepared.runtime.close()
        project.reset_app_dirs()
