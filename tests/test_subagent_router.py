"""Task-3: subagent tier routing through ProviderRouter."""

from __future__ import annotations

from zenagent.agent.loop import AgentTool, ToolResultAgent
from zenagent.events import AssistantEvent
from zenagent.providers.catalog import Model, ProviderConfig
from zenagent.providers.compat import CompatFlags
from zenagent.providers.router import RouterConfig
from zenagent.subagent.config import SubagentRuntimeConfig
from zenagent.subagent.policy import assemble_child_spec
from zenagent.subagent.tools import build_subagent_tools
from zenagent.types import AssistantMessage, Cost, TextContent, Usage


def _model(provider: str, model_id: str, *, reasoning: bool = False) -> Model:
    return Model(
        id=model_id,
        provider=provider,
        api="openai-completions",
        base_url=f"https://{provider}.test/v1",
        context_window=128_000,
        max_tokens=16_384,
        reasoning=reasoning,
        cost=Cost(),
        compat=CompatFlags(),
    )


def _catalog() -> dict[str, ProviderConfig]:
    return {
        "google": ProviderConfig(
            id="google",
            name="Google",
            base_url="https://google.test/v1",
            api_key_env="GOOGLE_API_KEY",
            adapter="openai-completions",
            models=[_model("google", "gemini-2.5-flash")],
        ),
        "anthropic": ProviderConfig(
            id="anthropic",
            name="Anthropic",
            base_url="https://anthropic.test/v1",
            api_key_env="ANTHROPIC_API_KEY",
            adapter="openai-completions",
            models=[_model("anthropic", "claude-sonnet-4-5", reasoning=True)],
        ),
        "zai": ProviderConfig(
            id="zai",
            name="Zai",
            base_url="https://zai.test/v1",
            api_key_env="ZAI_API_KEY",
            adapter="openai-completions",
            models=[_model("zai", "glm-5.3", reasoning=False)],
        ),
        "opencode-go": ProviderConfig(
            id="opencode-go",
            name="OpenCode Go",
            base_url="https://opencode.test/v1",
            api_key_env="OPENCODE_API_KEY",
            adapter="openai-completions",
            models=[_model("opencode-go", "deepseek-v4.1-flash")],
        ),
    }


def _keys(*, google: str = "gk", anthropic: str = "ak", zai: str = "zk") -> dict:
    def resolve_key(catalog, model):
        provider = catalog.get(model.provider)
        if provider is None:
            return None
        return {
            "GOOGLE_API_KEY": google,
            "ANTHROPIC_API_KEY": anthropic,
            "ZAI_API_KEY": zai,
            "OPENCODE_API_KEY": "ok",
        }.get(provider.api_key_env) or None

    return resolve_key


def _router_config(**overrides) -> RouterConfig:
    base = {
        "enabled": True,
        "fast": "google/gemini-2.5-flash",
        "balanced": "opencode-go/deepseek-v4.1-flash",
        "strong": "anthropic/claude-sonnet-4-5",
    }
    base.update(overrides)
    return RouterConfig(**base)


def _route_model(
    catalog: dict[str, ProviderConfig],
    config: RouterConfig,
    resolve_key,
):
    from zenagent.providers.router import ProviderRouter

    def route(*, explicit_model: str = "", tier: str = "", fallback_model, fallback_api_key: str):
        return ProviderRouter.resolve(
            catalog=catalog,
            config=config,
            fallback_model=fallback_model,
            fallback_api_key=fallback_api_key,
            explicit_model=explicit_model,
            tier=tier,
            resolve_key=resolve_key,
        )

    return route


class ChildStream:
    def __init__(self, text: str = "child answer") -> None:
        self.text = text
        self.models_seen: list[str] = []
        self.thinkings_seen: list[object] = []
        self.parent_model: Model | None = None

    async def __call__(self, model, messages, tools, options):
        self.models_seen.append(model.id)
        self.thinkings_seen.append(getattr(options, "thinking", None))
        self.parent_model = model
        partial = AssistantMessage(
            content=[],
            provider="p",
            model=model.id,
            usage=Usage(),
            stop_reason="pending",
            timestamp=0,
        )
        yield AssistantEvent(type="start", partial=partial)
        partial.content = [TextContent(self.text)]
        partial.usage = Usage(input=5, output=5, cost=Cost(total=0.001))
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")


def _read_tool() -> AgentTool:
    async def execute(call_id, args, abort, on_update=None):
        return ToolResultAgent(content=[TextContent(text="read ok")])

    return AgentTool(
        name="read_file",
        description="read_file tool",
        parameters={"type": "object", "properties": {}},
        execute=execute,
        approval="read",
    )


def _make_tool(
    *,
    stream: ChildStream,
    catalog: dict[str, ProviderConfig] | None = None,
    router_config: RouterConfig | None = None,
    resolve_key=None,
    keys_override=None,
    model: Model | None = None,
    api_key: str = "parent-key",
    **kwargs,
) -> AgentTool:
    cat = catalog if catalog is not None else _catalog()
    cfg = router_config if router_config is not None else _router_config()
    parent = model or _model("zai", "glm-5.3")

    def _resolve_model(raw: str) -> tuple[Model, str]:
        from zenagent.providers.catalog import resolve_model_ref

        m = resolve_model_ref(cat, raw)
        return m, "resolved-key"

    return build_subagent_tools(
        model=parent,
        api_key=api_key,
        stream_fn=stream,
        base_tools=[_read_tool()],
        get_config=lambda: SubagentRuntimeConfig(),
        resolve_model=_resolve_model,
        route_model=_route_model(cat, cfg, keys_override or resolve_key or _keys()),
        **kwargs,
    ).subagent


async def test_subagent_tier_routes_to_fast_model():
    stream = ChildStream()
    tool = _make_tool(stream=stream)

    result = await tool.execute("c1", {"prompt": "list files", "tier": "fast"}, None)

    assert not result.is_error, result.content[0].text
    assert stream.models_seen == ["gemini-2.5-flash"]
    assert result.details["model"] == "google/gemini-2.5-flash"
    assert result.details["requested_tier"] == "fast"
    assert result.details.get("route_fallback", "") == ""


async def test_subagent_model_fast_alias_normalizes_to_tier():
    stream = ChildStream()
    tool = _make_tool(stream=stream)

    result = await tool.execute("c1", {"prompt": "list files", "model": "fast"}, None)

    assert not result.is_error, result.content[0].text
    assert stream.models_seen == ["gemini-2.5-flash"]
    assert result.details["model"] == "google/gemini-2.5-flash"
    assert result.details["requested_tier"] == "fast"


async def test_subagent_explicit_model_overrides_tier():
    stream = ChildStream()
    tool = _make_tool(stream=stream)

    result = await tool.execute(
        "c1",
        {"prompt": "go", "model": "anthropic/claude-sonnet-4-5", "tier": "fast"},
        None,
    )

    assert not result.is_error, result.content[0].text
    assert stream.models_seen == ["claude-sonnet-4-5"]
    assert result.details["model"] == "anthropic/claude-sonnet-4-5"
    assert result.details.get("requested_tier", "") == ""


async def test_subagent_profile_precedence_and_thinking_override(tmp_path):
    # profile has model_override + thinking_override
    from zenagent.app.runtime.agent_profile import AgentProfile

    profile = AgentProfile(
        id="cheap",
        description="cheap profile",
        model_override="google/gemini-2.5-flash",
        thinking_override="low",
    )
    catalog = _catalog()
    parent = _model("zai", "glm-5.3")

    # 1) Inherit path when router disabled and no explicit args: profile model wins.
    # inject profile by calling assemble_child_spec directly
    spec = assemble_child_spec(
        model=parent,
        api_key="pk",
        thinking="off",
        base_tools=[_read_tool()],
        model_override="",
        resolve_model=lambda raw: (catalog["google"].models[0], "gk"),
        route_model=_route_model(catalog, _router_config(enabled=False), _keys()),
        sub_profile=profile,
        cwd=tmp_path,
    )
    assert spec.model.id == "gemini-2.5-flash"
    assert spec.thinking == "low"
    assert spec.requested_tier == ""
    assert spec.route_fallback == ""

    # 2) When tier resolves (router enabled), tier wins over profile.model_override
    #    and thinking is derived from the resolved model.
    spec2 = assemble_child_spec(
        model=parent,
        api_key="pk",
        thinking="off",
        base_tools=[_read_tool()],
        model_override="",
        tier="strong",
        resolve_model=lambda raw: (catalog["google"].models[0], "gk"),
        route_model=_route_model(catalog, _router_config(enabled=True), _keys()),
        sub_profile=profile,
        cwd=tmp_path,
    )
    assert spec2.model.id == "claude-sonnet-4-5"
    assert spec2.thinking == "medium"  # derived from reasoning=True, not profile low
    assert spec2.requested_tier == "strong"

    # 3) Explicit model arg beats tier and profile model_override.
    spec3 = assemble_child_spec(
        model=parent,
        api_key="pk",
        thinking="off",
        base_tools=[_read_tool()],
        model_override="zai/glm-5.3",
        tier="fast",
        resolve_model=lambda raw: (catalog["zai"].models[0], "zk"),
        route_model=_route_model(catalog, _router_config(enabled=True), _keys()),
        sub_profile=profile,
        cwd=tmp_path,
    )
    assert spec3.model.id == "glm-5.3"
    assert spec3.thinking == "off"  # non-reasoning
    assert spec3.requested_tier == ""


async def test_subagent_tier_fallback_records_reason_when_disabled_or_unconfigured():
    # disabled
    stream = ChildStream()
    tool = _make_tool(
        stream=stream,
        router_config=_router_config(enabled=False),
        model=_model("zai", "glm-5.3"),
    )
    res = await tool.execute("c1", {"prompt": "go", "tier": "fast"}, None)
    assert not res.is_error, res.content[0].text
    assert stream.models_seen == ["glm-5.3"]
    assert res.details["requested_tier"] == "fast"
    assert res.details["route_fallback"] == "router_disabled"
    assert res.details.get("model") == "zai/glm-5.3"

    # unconfigured tier
    stream2 = ChildStream()
    tool2 = _make_tool(
        stream=stream2,
        router_config=_router_config(fast=""),
        model=_model("zai", "glm-5.3"),
    )
    res2 = await tool2.execute("c1", {"prompt": "go", "tier": "fast"}, None)
    assert not res2.is_error
    assert res2.details["route_fallback"] == "tier_fast_unconfigured"

    # configured model but provider has no key
    stream3 = ChildStream()
    tool3 = _make_tool(
        stream=stream3,
        router_config=_router_config(fast="google/gemini-2.5-flash"),
        keys_override=_keys(google=""),
    )
    res3 = await tool3.execute("c1", {"prompt": "go", "tier": "fast"}, None)
    assert not res3.is_error
    assert res3.details["route_fallback"] == "tier_fast_unavailable:google/gemini-2.5-flash"
    assert stream3.models_seen == ["glm-5.3"]


async def test_subagent_resume_keeps_prior_model_unless_tier_passed():
    from zenagent.subagent.registry import close_subagent_manager

    catalog = _catalog()
    parent = _model("zai", "glm-5.3")

    # First spawn with tier="fast" -> google/gemini-2.5-flash
    stream = ChildStream()
    tool = _make_tool(
        stream=stream,
        catalog=catalog,
        router_config=_router_config(),
        model=parent,
    )
    first = await tool.execute("c1", {"prompt": "first", "tier": "fast"}, None)
    assert not first.is_error
    assert stream.models_seen == ["gemini-2.5-flash"]
    sub_id = first.details["subagent_id"]

    # Resume without tier -> keeps prior model (google/gemini-2.5-flash)
    resumed = await tool.execute("c2", {"prompt": "again", "resume": sub_id}, None)
    assert not resumed.is_error, resumed.content[0].text
    assert stream.models_seen[-1] == "gemini-2.5-flash"
    assert resumed.details["resumed_from"] == "c1"

    # Resume with a new tier -> re-resolves through ProviderRouter.
    resumed2 = await tool.execute(
        "c3", {"prompt": "harder", "resume": sub_id, "tier": "strong"}, None
    )
    assert not resumed2.is_error, resumed2.content[0].text
    assert stream.models_seen[-1] == "claude-sonnet-4-5"
    assert resumed2.details["requested_tier"] == "strong"
    await close_subagent_manager()
