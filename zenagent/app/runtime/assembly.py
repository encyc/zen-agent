"""Runtime assembly: turns ``RuntimeOptions`` into a live ``Runtime``.

Split out of ``zenagent.app.runtime.bootstrap`` so ``app.runtime.Runtime.bootstrap``
can delegate here without creating a cycle back into ``app.bootstrap`` (which
owns the higher-level frontend stack: ``ChatController`` / ``AppServices`` /
``CommandRegistry``).
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from zenagent import project
from zenagent.agent import Agent
from zenagent.app import subagent_runs
from zenagent.app.automation import run as _automation_run  # noqa: F401 - register automation trash/headless hooks
from zenagent.app.commands.compact import compact_in_run, compact_messages_in_memory
from zenagent.app.goal.state import GoalLimits
from zenagent.app.goal.verifier import CheckVerifier, ModelVerifier
from zenagent.app.modes import resolve_mode
from zenagent.app.permissions import (
    PermissionBroker,
    PermissionGate,
    build_permission_gate,
    compose_before_tool_call,
)
from zenagent.app.runtime import memory_switch, plugin_wiring, skills_recompose
from zenagent.app.runtime.agent_profile import AgentProfile
from zenagent.app.runtime.embedding import attach_session
from zenagent.app.runtime.types import RuntimeLike, RuntimeOptions
from zenagent.app.safety import GuardPolicy
from zenagent.app.sessions import records
from zenagent.app.sessions.journal import (
    attach_journal,
    journal_for,
    load_backup_policy,
)
from zenagent.app.sessions.meta import (
    SessionMetaRecorder,
    make_retry_recorder,
    mode_record,
)
from zenagent.app.sessions.metrics import MetricsSession
from zenagent.app.sessions.title import AutoTitler
from zenagent.app.support import (
    api_key_for,
    model_api_of,
    model_window_of,
    resolve_configured_model,
    resolve_model,
    resolve_task_model,
    session_id_for,
    usage_api_for_message,
)
from zenagent.config import (
    apply_user_config,
    load_user_config,
)
from zenagent.context_pipeline import ContextPipeline, ContextStage
from zenagent.extensions import load_extensions
from zenagent.i18n import t
from zenagent.llm_hints import HintCache
from zenagent.providers.catalog import Model, ProviderConfig, load_catalog
from zenagent.providers.router import ProviderRouter, RouteDecision, RouterConfig
from zenagent.skills import default_skill_roots, discover_skills
from zenagent.subagent import CompactorFactory, build_subagent_tools
from zenagent.subagent.config import SubagentRuntimeConfig
from zenagent.templates import default_template_roots, discover_templates
from zenagent.tools import base_tools
from zenagent.tools.todo import build_todo_tool
from zenagent.trace import TraceRecorder
from zenagent.types import SystemMessage

if TYPE_CHECKING:
    from zenagent.providers.registry import StreamFn

__all__ = ["apply_app_providers", "assemble", "attach_mid_run_compactor", "make_rewind_stage"]


def _split_system(messages: list) -> tuple[SystemMessage | None, list]:
    """Split the loop's request into its system prefix and the transcript.

    ``transform_context`` receives ``[system, *state.messages]``; rewind
    positions are recorded against ``state.messages``, so the projection must
    run on the transcript half or every index drifts by one.
    """
    if messages and isinstance(messages[0], SystemMessage):
        return messages[0], list(messages[1:])
    return None, list(messages)


def make_rewind_stage(runtime: RuntimeLike) -> ContextStage:
    """Build the pre-prune context stage that applies and persists rewind."""

    async def _rewind_stage(messages: list) -> list:
        system, transcript = _split_system(messages)
        report = (
            runtime.rewind.report_message()
            if runtime.rewind.armed and not runtime.rewind.recorded
            else None
        )
        projected = runtime.rewind.transform(transcript, report=report)
        await runtime._persist_rewind_branch(report)
        return [system, *projected] if system is not None else list(projected)

    return _rewind_stage


def apply_app_providers(
    catalog: dict[str, ProviderConfig],
    app: object | None,
    *,
    runtime_overrides: dict[str, ProviderConfig] | None = None,
) -> dict[str, ProviderConfig]:
    """Merge ``app.providers`` (and optional runtime overrides) into ``catalog``."""
    if app is not None:
        raw = getattr(app, "providers", ())
        items = raw() if callable(raw) else raw
        for provider in items:
            catalog[provider.id] = provider
    if runtime_overrides:
        catalog.update(runtime_overrides)
    return catalog


def attach_mid_run_compactor(runtime: RuntimeLike, agent: Agent) -> None:
    """Wire mid-run turn-boundary compaction onto ``agent``.

    Flushes pending transcript appends before writing the compaction boundary
    and resets ``guard.last_usage`` + ``rewind`` afterwards so the fresh summary
    is never pruned on the next turn.
    """

    async def _compact_mid_run(messages, usage):
        if not getattr(runtime, "auto_compact", True):
            return None
        if not await runtime._flush_unpersisted(runtime.session):
            return None
        run = getattr(agent, "_run", None)
        abort = run.abort if run is not None else None
        compacted = await compact_in_run(
            messages,
            usage,
            agent=agent,
            session=runtime.session,
            threshold=runtime.limits.compact_threshold,
            abort=abort,
        )
        if compacted is not None:
            runtime.guard.reset_usage()
            runtime.rewind.clear()
        return compacted

    agent.compact_context = _compact_mid_run


def _rebind_cwd_tools(runtime: RuntimeLike, active_tools, wt_cwd: Path):
    """Replace only cwd-bound builtin fs/bash tools, preserving MCP/ext tools."""
    bound_map = {
        tool.name: tool
        for tool in base_tools(
            runtime.ask_tool,
            shell_max_output_bytes=runtime.limits.shell_max_output_bytes,
            cwd=wt_cwd,
        )
        if tool.name
        in {
            "read_file",
            "read_image",
            "write_file",
            "edit_file",
            "list_dir",
            "bash",
            "glob",
            "grep",
        }
    }
    return [bound_map.get(tool.name, tool) for tool in active_tools]


def _build_subagent_tools(
    runtime: RuntimeLike,
    stream_fn,
    gate: PermissionGate | PermissionBroker,
    options: RuntimeOptions | None = None,
):
    app = getattr(options, "app", None) if options is not None else None
    if app is None:
        runtime_options = getattr(runtime, "_options", None)
        app = getattr(runtime_options, "app", None)
    sub_profiles = app.subagent_profile_map if app is not None else None
    option_retries = getattr(options, "retries", 0) if options is not None else 0

    def _get_config() -> SubagentRuntimeConfig:
        base = SubagentRuntimeConfig.from_user_config(
            runtime.user_config,
            loop_guard_threshold=runtime.limits.loop_guard_threshold,
            max_result_bytes=runtime.limits.max_result_bytes,
        )
        retries = max(base.retries, option_retries)
        return base if retries == base.retries else replace(base, retries=retries)

    def _compactor_factory(live_model: Model, live_key: str) -> CompactorFactory | None:
        if not runtime.auto_compact:
            return None

        async def _compact(messages, usage):
            res = await compact_messages_in_memory(
                messages,
                usage,
                model=live_model,
                api_key=live_key,
                session_id=session_id_for(live_model),
                stream_fn=stream_fn,
                threshold=runtime.limits.compact_threshold,
                usage_source="subagent",
                preserve_goal_anchor=True,
            )
            if res is None:
                return None
            summary_msg, tail = res
            return [summary_msg, *tail]

        return _compact

    def _route_model(
        *,
        explicit_model: str = "",
        tier: str = "",
        fallback_model: Model,
        fallback_api_key: str,
    ) -> RouteDecision:
        router_cfg = getattr(runtime.user_config, "router", RouterConfig())
        return ProviderRouter.resolve(
            catalog=runtime.catalog,
            config=router_cfg,
            fallback_model=fallback_model,
            fallback_api_key=fallback_api_key,
            explicit_model=explicit_model,
            tier=tier,
        )

    return build_subagent_tools(
        model=lambda: runtime.agent.model,
        base_tools=base_tools(
            runtime.ask_tool, cwd=runtime.cwd, session_root=runtime.root
        ),
        get_config=_get_config,
        get_observer=lambda: runtime.subagent_observer,
        run_sink=subagent_runs.SubagentRunSink(runtime),
        api_key=lambda: runtime.agent.api_key,
        stream_fn=stream_fn,
        thinking=lambda: runtime.agent.thinking,
        live_tools=lambda: runtime.tool_registry.active(),
        mode=lambda: runtime.mode,
        resolve_model=lambda raw: resolve_task_model(runtime.catalog, raw),
        route_model=_route_model,
        session_id_for=session_id_for,
        session_path=runtime.session.path,
        artifact_sink=lambda tool_name, text: (
            runtime.artifact_sink(tool_name, text)
            if runtime.artifact_sink is not None
            else None
        ),
        before_tool_call=gate.before_tool_call,
        cwd=lambda: runtime.cwd,
        rebind_tools=lambda active, wt_cwd: _rebind_cwd_tools(
            runtime, active, wt_cwd
        ),
        subagent_profiles=sub_profiles,
        session_skills=lambda: skills_recompose.all_session_skills(runtime),
        main_before_tool_call=runtime.profile.before_tool_call,
        root=lambda: runtime.root,
        max_skill_body_bytes=runtime.limits.max_body_bytes,
        compactor_factory=_compactor_factory,
    )


def _resolve_model_and_gate(
    runtime: RuntimeLike,
    options: RuntimeOptions,
    *,
    assume_yes: bool,
    gate: PermissionGate | PermissionBroker | None,
    allow_missing_key: bool,
    provider_overrides: dict[str, ProviderConfig] | None = None,
) -> tuple[Model | None, str, PermissionGate | PermissionBroker]:
    if options.app is not None:
        project.configure_app_dirs(
            options.app.home_dir_name, options.app.project_dir_name
        )
    requested = (
        Path(options.root).expanduser()
        if options.root is not None
        else Path.cwd()
    )
    runtime.cwd = requested.resolve()
    if not runtime.cwd.is_dir():
        raise RuntimeError(f"project root is not a directory: {runtime.cwd}")
    runtime.root = project.find_project_root(runtime.cwd)
    runtime.profile = (
        options.app.main_profile
        if options.app is not None and options.profile == AgentProfile()
        else options.profile
    )
    runtime.user_config = load_user_config(cwd=runtime.root)
    runtime.memory_enabled, runtime.memory_source = memory_switch.resolve(
        flag=options.memory,
        config_value=runtime.user_config.memory_enabled,
        root=runtime.root,
    )
    from zenagent.app.runtime.provider_reload import set_provider_overrides

    set_provider_overrides(runtime, provider_overrides)
    base_catalog = apply_app_providers(
        load_catalog(), options.app, runtime_overrides=provider_overrides
    )
    runtime.catalog = apply_user_config(
        base_catalog, runtime.user_config, runtime.warnings
    )
    if options.model_id:
        model = resolve_model(runtime.catalog, options.model_id)
    elif runtime.user_config.default_model:
        model = resolve_configured_model(
            runtime.catalog,
            runtime.user_config.default_model,
            runtime.warnings,
        )
    elif runtime.profile.model_override:
        model = resolve_model(runtime.catalog, runtime.profile.model_override)
    elif options.no_default_model:
        # The desktop shell boots with no model selected rather than silently
        # claiming a catalog default: the picker is the only way a model is
        # chosen, so the model chip can never name one the user never picked.
        model = None
    else:
        model = resolve_model(runtime.catalog, None)
    runtime.model = model

    api_key: str
    if model is None:
        api_key = options.api_key if options.api_key is not None else ""
    else:
        resolved = (
            options.api_key
            if options.api_key is not None
            else api_key_for(runtime.catalog, model)
        )
        if resolved is None:
            provider = runtime.catalog.get(model.provider)
            env_name = provider.api_key_env if provider else "the provider's API key"
            if not allow_missing_key:
                raise RuntimeError(
                    t("runtime.missing_key", model=model.id, env=env_name)
                )
            runtime.missing_api_key = env_name
            api_key = ""
        else:
            api_key = resolved

    mode = resolve_mode(
        explicit=options.mode,
        assume_yes=assume_yes,
        read_only=options.read_only,
    )
    runtime._mode = mode

    policy = GuardPolicy.from_config(
        runtime.user_config,
        cwd=runtime.root,
        allow_outside=options.allow_outside,
        allow_destructive=options.allow_destructive,
        allow_protected=options.allow_protected,
    )
    if gate is None:
        gate = build_permission_gate(
            assume_yes=assume_yes,
            interactive=False,
            allow_dangerous=options.allow_dangerous,
            allow=runtime.user_config.tool_allow,
            deny=runtime.user_config.tool_deny,
            mode=mode,
            read_only=options.read_only,
            policy=policy,
            rules=runtime.user_config.policy_rules,
        )
    elif hasattr(gate, "set_mode"):
        gate.set_mode(mode)
        if options.read_only:
            inner = getattr(gate, "gate", gate)
            if hasattr(inner, "read_only"):
                inner.read_only = True
    runtime.gate = gate
    return model, api_key, gate


async def _load_contributions(
    runtime: RuntimeLike,
    options: RuntimeOptions,
    *,
    model: Model | None,
    stream_fn: StreamFn | None,
    gate: PermissionGate | PermissionBroker,
    scaffold: bool,
) -> None:
    if scaffold:
        runtime.journal = journal_for(
            runtime.session.path, load_backup_policy(runtime.user_config)
        )
    runtime.todo_tool = build_todo_tool(runtime.session.path)
    from zenagent.tools.jobs import acquire_job_manager

    runtime._jobs_acquired = True
    acquire_job_manager()
    from zenagent.tools.lsp import acquire_clients

    runtime._lsp_acquired = True
    acquire_clients()
    assembly = await plugin_wiring.boot_contributions(runtime, options)

    runtime._options = options
    if runtime.profile.skills and options.tools is None:
        skills, warnings = discover_skills(
            skills_recompose.effective_skill_roots(
                runtime, default_roots_fn=default_skill_roots
            )
        )
        runtime.skills = skills_recompose.apply_skill_filter(
            runtime, skills_recompose.active_skills(skills)
        )
        runtime.warnings.extend(f"skills {warning}" for warning in warnings)

    if runtime.profile.templates:
        runtime.templates, warnings = discover_templates(
            default_template_roots(runtime.root)
        )
        runtime.warnings.extend(f"templates {warning}" for warning in warnings)

    runtime.extension_files = [
        *runtime.user_config.extensions,
        *options.extension_paths,
        *(assembly.extension_files if assembly else []),
    ]
    loaded = load_extensions(runtime.extension_files)
    runtime.warnings.extend(f"extension {warning}" for warning in loaded.warnings)
    runtime._extension_tools = list(loaded.tools)
    runtime.extension_commands = dict(loaded.commands)
    runtime.hooks = loaded.hooks
    runtime._extension_prompt = loaded.prompt_text
    runtime._extension_sections = tuple(loaded.sections.items())

    runtime.auto_compact = options.auto_compact
    runtime._custom_tools = (
        list(options.tools) if options.tools is not None else None
    )
    runtime.guard = ContextPipeline(
        model_window_of(model),
        api=model_api_of(model),
        stages=[make_rewind_stage(runtime)],
    )
    if scaffold or bool(options.app and options.app.subagent_profiles):
        runtime.subagent_tools = _build_subagent_tools(
            runtime, stream_fn, gate, options
        )
    runtime._recompose()


async def _attach_agent_and_subscribers(
    runtime: RuntimeLike,
    options: RuntimeOptions,
    *,
    model: Model | None,
    api_key: str,
    stream_fn: StreamFn | None,
    gate: PermissionGate | PermissionBroker,
    scaffold: bool,
) -> None:
    thinking = options.thinking
    if thinking is None:
        thinking = runtime.profile.thinking_override
    # No model selected: leave thinking unset so the first ``/model`` pick
    # derives it from the chosen model instead of a stale default.
    if thinking is None and model is not None:
        thinking = "medium" if model.reasoning else "off"
    prompt = runtime._prompt_with_mode()
    agent = Agent(
        model=model,
        system_prompt=prompt,
        tools=runtime._base_tools,
        api_key=api_key,
        thinking=thinking,
        session_id=session_id_for(model),
        stream_fn=stream_fn,
        before_tool_call=compose_before_tool_call(
            gate.before_tool_call, runtime.profile.before_tool_call
        ),
        transform_context=runtime._transform_context,
        loop_guard_threshold=runtime.limits.loop_guard_threshold,
        max_result_bytes=runtime.limits.max_result_bytes,
        retries=options.retries,
        artifact_sink=runtime.artifact_sink,
    )
    attach_mid_run_compactor(runtime, agent)
    agent.subscribe(runtime.guard.on_event)
    runtime.agent = agent
    runtime.apply_mcp_tools()
    runtime.goal.configure(
        limits=GoalLimits.from_limits(runtime.limits),
        verifier=ModelVerifier(
            stream_fn=agent.stream_fn,
            model=lambda: runtime.agent.model,
            api_key=lambda: runtime.agent.api_key,
            max_tokens=runtime.limits.goal_verifier_max_tokens,
        ),
        check_verifier=CheckVerifier(
            runtime.limits.goal_check_timeout_s,
            cwd=runtime.cwd,
            sandbox_mode=options.sandbox_mode,  # type: ignore[arg-type]
        ),
    )
    runtime._subscribe_hooks()
    if options.trace:
        runtime.trace_path = str(options.trace)
        runtime.tracer = TraceRecorder(options.trace)
        agent.subscribe(runtime.tracer)
        if hasattr(gate, "on_decision"):
            gate.on_decision = runtime.tracer.record_policy
    from zenagent.app.sessions.metrics import default_metrics_path

    metrics_target = (
        Path(options.metrics)
        if options.metrics
        else default_metrics_path(runtime.root)
    )
    runtime.metrics_path = metrics_target
    runtime._metrics = MetricsSession(metrics_target)
    runtime._metrics.start(agent)

    # Memory usage: which notes the model actually opens. Advisory and
    # machine-local (beside metrics.jsonl, never in the git-shared library);
    # the memory tool is read-tier and must not write this itself. The
    # observer needs no slot on the runtime: the sidecar path is derivable
    # from the root, and a listener only lives as long as the agent.
    from zenagent.app.sessions.memory_usage import (
        MemoryUsageObserver,
        memory_usage_path,
    )

    MemoryUsageObserver(
        memory_usage_path(runtime.root),
        session=lambda: (
            runtime.session.path.stem
            if getattr(runtime, "session", None) is not None
            else None
        ),
    ).attach(agent)

    # Best-effort local usage ledger: every safe_stream terminal event lands
    # in ~/.zenagent/usage (test isolation comes from conftest's
    # zenagent_home monkeypatch). SDK embeddings never mount it.
    from zenagent.usage_ledger import ensure_default_ledger_registered

    ensure_default_ledger_registered()

    agent.subscribe(runtime._record_unpersisted)

    async def persist(event) -> None:
        if event.type != "agent_end":
            return
        await runtime._flush_unpersisted(runtime.session)
        if runtime._metrics is not None:
            await asyncio.to_thread(runtime._metrics.flush, runtime.agent)

    agent.subscribe(persist)
    meta_recorder = SessionMetaRecorder(lambda: runtime.session)
    agent.subscribe(meta_recorder)
    agent.on_retry = make_retry_recorder(lambda: runtime.session)
    if stream_fn is None and scaffold:
        titler = AutoTitler(runtime)
        runtime.auto_titler = titler
        agent.subscribe(titler)
        runtime.hint_cache = HintCache()
    if scaffold:
        # Background memory consolidation rides the same post-run seam as the
        # namer; it is gated on real work and killable by a pref.
        from zenagent.app.sessions.memory_consolidate import attach_consolidator

        attach_consolidator(runtime)
    runtime.session.append_meta(mode_record(runtime._mode))
    if runtime.journal is not None:
        attach_journal(agent, runtime.journal)
    if runtime.session.messages:
        agent.replace_messages(
            await records.repair_interrupted_run(
                runtime.session, runtime.session.messages
            )
        )
        runtime.guard.sync_transcript(
            runtime.session.messages,
            resolve_api=lambda msg: usage_api_for_message(
                msg, runtime.catalog, runtime.guard.api
            ),
        )
    runtime.warnings.extend(
        f"session {warning}" for warning in runtime.session.warnings
    )


async def assemble(
    runtime: RuntimeLike,
    options: RuntimeOptions,
    *,
    stream_fn: StreamFn | None = None,
    assume_yes: bool = False,
    gate: PermissionGate | PermissionBroker | None = None,
    allow_missing_key: bool = False,
    provider_overrides: dict[str, ProviderConfig] | None = None,
) -> None:
    """Assemble one runtime from ``options`` (the body of ``Runtime.bootstrap``).

    A failure anywhere after the session opened rolls the partial runtime down
    and re-raises untouched.
    """
    effective_stream_fn = (
        stream_fn
        if stream_fn is not None
        else (options.app.stream_fn if options.app is not None else None)
    )
    model, api_key, resolved_gate = _resolve_model_and_gate(
        runtime,
        options,
        assume_yes=assume_yes,
        gate=gate,
        allow_missing_key=allow_missing_key,
        provider_overrides=provider_overrides,
    )
    runtime.session = (
        attach_session(runtime, options.session_path, options.resume)
        if options.session_path is not None
        else runtime._open_session(options.resume)
    )
    scaffold = (
        options.coding_scaffolding
        if options.coding_scaffolding is not None
        else (
            options.app.coding_scaffolding_default
            if options.app is not None
            else True
        )
    )
    try:
        await _load_contributions(
            runtime,
            options,
            model=model,
            stream_fn=effective_stream_fn,
            gate=resolved_gate,
            scaffold=scaffold,
        )
        await _attach_agent_and_subscribers(
            runtime,
            options,
            model=model,
            api_key=api_key,
            stream_fn=effective_stream_fn,
            gate=resolved_gate,
            scaffold=scaffold,
        )
        return
    except BaseException:
        with contextlib.suppress(Exception):
            await runtime.close()
        raise
