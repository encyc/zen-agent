import asyncio

from zenagent import project
from zenagent.app.agent_profile import AgentProfile, PromptBuildContext
from zenagent.app.app_spec import AppCommandSpec, ZenAppSpec
from zenagent.app.bootstrap import prepare
from zenagent.app.command_types import CommandResult
from zenagent.app.permissions import compose_before_tool_call
from zenagent.app.runtime import RuntimeOptions
from zenagent.app.skills_recompose import all_session_skills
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
