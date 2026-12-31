# ContextPipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Consolidate ZenAgent's scattered context guard, pruning, token estimation, and budget state transitions into a thin, composable `zenagent/context_pipeline.py` module without changing existing runtime behavior or layering boundaries.

**Architecture:** Extract `PRUNE_TRIGGER`, `PRUNE_TARGET`, `token_estimate`, `naive_overflow_prune`, and a new `ContextPipeline` dataclass (with `ContextGuard = ContextPipeline` alias) into `zenagent/context_pipeline.py`, unify token estimation on `zenagent.providers.limits.estimate_prompt_tokens`, keep backwards-compatible re-exports in `zenagent/config.py`, and route main runtime (`[make_rewind_stage(runtime)]`) plus subagent (`[]`) and all transcript/model state transitions through `ContextPipeline`.

**Tech Stack:** Python 3.11+ (stdlib only beyond existing `httpx` kernel dep), `pytest` + `pytest-asyncio`, `ruff`, `mypy`, `scripts/check.sh`.

**Spec:** [docs/superpowers/specs/2026-12-31-context-pipeline-design.md](../specs/2026-12-31-context-pipeline-design.md)

## Global Constraints

- Python `>=3.11` compatible; zero new dependencies.
- Layering invariants (`tests/test_layering.py`): `zenagent/context_pipeline.py` only imports stdlib plus `zenagent.context_budget`, `zenagent.providers.limits`, `zenagent.types` (never `app/`, `cli/`, `bot/`, `subagent/`, `swarm/`); zero runtime import cycles (`python3 scripts/import_graph.py --runtime`); `zenagent/app/` file layout unchanged (`test_app_subpackage_layout_is_exact`).
- Do NOT modify `zenagent/agent/loop.py`, `zenagent/agent/result_budget.py`, `zenagent/providers/history.py`, or `zenagent/providers/limits.py`.
- Strict `mypy`: `zenagent/context_pipeline.py` must pass `uv run mypy zenagent` with zero errors (do NOT add to `[tool.mypy.overrides]` `ignore_errors`).
- Shape budget (`docs/architecture/budget.json`): `Runtime` metrics (`public <= 23`, `attrs <= 68`, `wmc <= 82`) must not grow; if any tracked metric drops by `> 10`, run `python3 scripts/check_shape.py --update` to tighten baseline.
- Full Python gate `bash scripts/check.sh` must exit 0 before completion.

## Review Focus

1. CJK-heavy transcript whose real token count exceeds 85% of `context_window` triggers `naive_overflow_prune` (previously missed by `len(json) // 4`). -> Task 1
2. Sync and async `stages` execute in declared order *before* `naive_overflow_prune`, so a shrinking stage prevents unnecessary turn drops. -> Task 1
3. `set_model()` after a response from a different wire dialect (`anthropic-messages` -> `openai-completions`) updates `context_window` and `api` while preserving `last_usage` and `last_usage_api`. -> Task 1
4. `sync_transcript()` with an empty or assistant-free transcript clears stale `last_usage` and `last_usage_api` instead of leaving old high usage behind. -> Task 1
5. `zenagent.config` re-exports (`ContextGuard`, `ContextPipeline`, `PRUNE_TRIGGER`, `PRUNE_TARGET`, `naive_overflow_prune`, `token_estimate`) point to identical objects in `zenagent.context_pipeline`, with 0 runtime import cycles. -> Task 2

---

### Task 1: Create `zenagent/context_pipeline.py` and unit tests

**Files:**
- Create: `zenagent/context_pipeline.py`
- Create: `tests/test_context_pipeline.py`

**Interfaces:**
- Consumes: `zenagent.context_budget.projected_occupancy`, `zenagent.providers.limits.estimate_prompt_tokens`, `zenagent.types.{AssistantMessage, Message, Usage}`
- Produces in `zenagent/context_pipeline.py`:
  - `PRUNE_TRIGGER: float = 0.85`
  - `PRUNE_TARGET: float = 0.70`
  - `ContextStage = Callable[[list[Message]], Awaitable[list[Message]] | list[Message]]`
  - `token_estimate(messages: list[Message], last_usage: Usage | None = None, *, api: str = "") -> int`
  - `async def naive_overflow_prune(messages: list[Message], context_window: int, last_usage: Usage | None = None, *, api: str = "") -> list[Message]`
  - `@dataclass class ContextPipeline`:
    - fields: `context_window: int`, `last_usage: Usage | None = None`, `api: str = ""`, `last_usage_api: str = ""`, `stages: list[ContextStage] = field(default_factory=list)`
    - `on_event(self, event: Any) -> None`
    - `set_model(self, context_window: int, api: str = "") -> None`
    - `reset_usage(self) -> None`
    - `sync_transcript(self, messages: Sequence[Message], *, resolve_api: Callable[[AssistantMessage], str] | None = None) -> None`
    - `effective_usage_api(self, fallback: str = "") -> str`
    - `occupancy(self, messages: Sequence[Message] = ()) -> int`
    - `async def transform(self, messages: list[Message]) -> list[Message]`
  - `ContextGuard = ContextPipeline`

- [ ] **Step 1: Write failing tests in `tests/test_context_pipeline.py`**

```python
"""Tests for zenagent.context_pipeline."""

from zenagent.context_pipeline import (
    PRUNE_TARGET,
    PRUNE_TRIGGER,
    ContextGuard,
    ContextPipeline,
    naive_overflow_prune,
    token_estimate,
)
from zenagent.events import AgentEvent, CompactionNotice
from zenagent.types import (
    AssistantMessage,
    SystemMessage,
    TextContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)


def _assistant(text: str = "ok", *, usage: Usage | None = None) -> AssistantMessage:
    return AssistantMessage(
        content=[TextContent(text=text)],
        provider="p",
        model="m",
        usage=usage or Usage(),
        stop_reason="stop",
        timestamp=1,
    )


def test_constants_and_compat_alias():
    assert PRUNE_TRIGGER == 0.85
    assert PRUNE_TARGET == 0.70
    assert ContextGuard is ContextPipeline


async def test_cjk_heavy_transcript_triggers_overflow_prune():
    """Review Focus #1: CJK tokens are ~1/char, not len(json)//4."""
    sys_msg = SystemMessage(content="系统提示", timestamp=0)
    messages = [
        sys_msg,
        UserMessage(content="中" * 300, timestamp=1),
        _assistant("答" * 200),
        UserMessage(content="新问题", timestamp=2),
        _assistant("新回答"),
    ]
    assert token_estimate(messages) > 500
    pruned = await naive_overflow_prune(messages, context_window=500)
    assert len(pruned) < len(messages)
    assert pruned[0] is sys_msg
    assert pruned[-2:] == messages[-2:]


async def test_stages_run_in_order_before_overflow_prune():
    """Review Focus #2: sync + async stages execute before prune."""
    order: list[str] = []

    def shrink_sync(msgs: list):
        order.append("sync")
        return [msgs[0], *msgs[-2:]]

    async def tag_async(msgs: list):
        order.append("async")
        return list(msgs)

    pipeline = ContextPipeline(
        context_window=500,
        api="openai-completions",
        stages=[shrink_sync, tag_async],
    )
    messages = [
        SystemMessage(content="sys", timestamp=0),
        UserMessage(content="x" * 2000, timestamp=1),
        _assistant("y" * 2000),
        UserMessage(content="last", timestamp=2),
        _assistant("done"),
    ]
    out = await pipeline.transform(messages)
    assert order == ["sync", "async"]
    assert len(out) == 3
    assert out[0].content == "sys"
    assert out[-2:] == messages[-2:]


def test_set_model_preserves_last_usage_dialect():
    """Review Focus #3: cross-provider switch keeps last_usage & last_usage_api."""
    pipeline = ContextPipeline(context_window=4000, api="anthropic-messages")
    usage = Usage(input=100, cache_read=1800, cache_write=100, output=50)
    pipeline.on_event(AgentEvent(type="message_end", message=_assistant(usage=usage)))

    pipeline.set_model(8000, "openai-completions")

    assert pipeline.context_window == 8000
    assert pipeline.api == "openai-completions"
    assert pipeline.last_usage is usage
    assert pipeline.last_usage_api == "anthropic-messages"
    assert pipeline.effective_usage_api() == "anthropic-messages"
    assert pipeline.occupancy() == 2050


def test_sync_transcript_clears_stale_usage_when_no_assistant():
    """Review Focus #4: empty or assistant-free transcript resets usage."""
    pipeline = ContextPipeline(context_window=2000, api="anthropic-messages")
    pipeline.on_event(
        AgentEvent(type="message_end", message=_assistant(usage=Usage(input=900)))
    )
    assert pipeline.last_usage is not None

    pipeline.sync_transcript([])
    assert pipeline.last_usage is None
    assert pipeline.last_usage_api == ""
    assert pipeline.effective_usage_api() == "anthropic-messages"

    pipeline.on_event(
        AgentEvent(type="message_end", message=_assistant(usage=Usage(input=500)))
    )
    pipeline.sync_transcript([UserMessage(content="only user", timestamp=1)])
    assert pipeline.last_usage is None
    assert pipeline.last_usage_api == ""


def test_sync_transcript_uses_resolve_api_and_reset_usage():
    pipeline = ContextPipeline(context_window=2000, api="openai-completions")
    usage = Usage(input=100, cache_read=700, cache_write=50, output=20)
    msg = _assistant(usage=usage)
    pipeline.sync_transcript(
        [UserMessage(content="hi", timestamp=1), msg],
        resolve_api=lambda _m: "anthropic-messages",
    )
    assert pipeline.last_usage is usage
    assert pipeline.last_usage_api == "anthropic-messages"
    assert pipeline.occupancy([UserMessage(content="hi", timestamp=1), msg]) == 870

    pipeline.reset_usage()
    assert pipeline.last_usage is None
    assert pipeline.last_usage_api == ""


def test_on_event_resets_usage_on_context_compacted():
    pipeline = ContextPipeline(context_window=2000, api="openai-completions")
    pipeline.on_event(
        AgentEvent(type="message_end", message=_assistant(usage=Usage(input=1800)))
    )
    assert pipeline.last_usage is not None

    pipeline.on_event(
        AgentEvent(
            type="context_compacted",
            compaction=CompactionNotice(
                reason="auto", before_messages=10, after_messages=3, dropped_messages=7
            ),
        )
    )
    assert pipeline.last_usage is None
    assert pipeline.last_usage_api == ""


async def test_naive_overflow_prune_preserves_atomic_tool_pairs():
    sys_msg = SystemMessage(content="sys", timestamp=0)
    anchor = UserMessage(content="investigate", timestamp=1)
    messages = [sys_msg, anchor]
    for i in range(6):
        messages.append(
            AssistantMessage(
                content=[
                    TextContent(text="think " * 40),
                    ToolCall(id=f"c{i}", name="bash", arguments={"cmd": "echo " * 20}),
                ],
                provider="p",
                model="m",
                usage=Usage(),
                stop_reason="tool_use",
                timestamp=1,
            )
        )
        messages.append(
            ToolResultMessage(
                tool_call_id=f"c{i}",
                tool_name="bash",
                content=[TextContent(text="out " * 60)],
                is_error=False,
                timestamp=2,
            )
        )

    pruned = await naive_overflow_prune(messages, context_window=800)
    assert pruned[0] is sys_msg
    assert pruned[1] is anchor
    assert pruned[-2:] == messages[-2:]
    call_ids = [
        b.id
        for m in pruned
        if isinstance(m, AssistantMessage)
        for b in m.content
        if isinstance(b, ToolCall)
    ]
    result_ids = [m.tool_call_id for m in pruned if isinstance(m, ToolResultMessage)]
    assert call_ids == result_ids
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_context_pipeline.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'zenagent.context_pipeline'`

- [ ] **Step 3: Implement `zenagent/context_pipeline.py`**

Move `_split_turns`, `_split_turn_steps`, `naive_overflow_prune`, `token_estimate`, `PRUNE_TRIGGER`, and `PRUNE_TARGET` from `zenagent/config.py`, replacing `_estimate_chars` with `zenagent.providers.limits.estimate_prompt_tokens`. Implement `ContextPipeline` with exact dataclass fields and methods from the Interfaces block (`stages` runs sequentially, awaiting `inspect.isawaitable(result)` when needed, before calling `naive_overflow_prune`). Export `ContextGuard = ContextPipeline` and full `__all__`.

- [ ] **Step 4: Run tests and typecheck to verify pass**

Run: `uv run pytest tests/test_context_pipeline.py -v && uv run mypy zenagent/context_pipeline.py`
Expected: all tests PASS, mypy reports `Success: no issues found in 1 source file`.

- [ ] **Step 5: Commit**

```bash
git add zenagent/context_pipeline.py tests/test_context_pipeline.py
git commit -m "refactor(context): add zenagent.context_pipeline with unified estimator and stages"
```

---

### Task 2: Re-export compatibility shim in `zenagent/config.py`

**Files:**
- Modify: `zenagent/config.py`
- Modify: `tests/test_context_pipeline.py`

**Interfaces:**
- Consumes: `zenagent.context_pipeline.{ContextGuard, ContextPipeline, PRUNE_TARGET, PRUNE_TRIGGER, naive_overflow_prune, token_estimate}`
- Produces: identical re-exports from `zenagent.config` (all listed in `__all__` except constants if kept module-level; include `PRUNE_TRIGGER`, `PRUNE_TARGET`, `ContextGuard`, `ContextPipeline`, `naive_overflow_prune`, `token_estimate`).

- [ ] **Step 1: Add Review Focus #5 test to `tests/test_context_pipeline.py`**

```python
def test_config_reexports_are_identical_objects():
    """Review Focus #5: zenagent.config keeps identity-equal compat exports."""
    import zenagent.config as cfg
    import zenagent.context_pipeline as cp

    assert cfg.ContextGuard is cp.ContextGuard
    assert cfg.ContextPipeline is cp.ContextPipeline
    assert cfg.PRUNE_TRIGGER == cp.PRUNE_TRIGGER
    assert cfg.PRUNE_TARGET == cp.PRUNE_TARGET
    assert cfg.naive_overflow_prune is cp.naive_overflow_prune
    assert cfg.token_estimate is cp.token_estimate
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_context_pipeline.py::test_config_reexports_are_identical_objects -v`
Expected: FAIL (`ContextGuard is not cp.ContextGuard` / missing `ContextPipeline`).

- [ ] **Step 3: Replace moved definitions in `zenagent/config.py` with re-exports**

Replace `PRUNE_TRIGGER`, `PRUNE_TARGET`, `_estimate_chars`, `token_estimate`, `_split_turns`, `_split_turn_steps`, `naive_overflow_prune`, and `ContextGuard` in `zenagent/config.py` with imports from `zenagent.context_pipeline`. Add `"ContextPipeline"` to `__all__`. Remove imports that become unused (`projected_occupancy`, `AssistantMessage`, `Message`, `Usage` if unused elsewhere in `config.py`).

- [ ] **Step 4: Run tests and import graph check**

Run: `uv run pytest tests/test_context_pipeline.py tests/test_context_guard.py tests/test_config.py -q && python3 scripts/import_graph.py --runtime`
Expected: all tests PASS; `cycle groups: 0`.

- [ ] **Step 5: Commit**

```bash
git add zenagent/config.py tests/test_context_pipeline.py
git commit -m "refactor(config): re-export context pipeline primitives for compatibility"
```

---

### Task 3: Wire `ContextPipeline` across Runtime, Compaction, Model Switching, Provider Reload, Support, and Subagent

**Files:**
- Modify: `zenagent/app/runtime/core.py`
- Modify: `zenagent/app/runtime/assembly.py`
- Modify: `zenagent/app/compaction_chat.py`
- Modify: `zenagent/app/models.py`
- Modify: `zenagent/app/runtime/provider_reload.py`
- Modify: `zenagent/app/support.py`
- Modify: `zenagent/subagent/runtime.py`
- Modify: `tests/test_app_runtime.py`

**Interfaces:**
- Consumes: `zenagent.context_pipeline.ContextPipeline`, `zenagent.app.support.usage_api_for_message`
- Produces:
  - `make_rewind_stage(runtime: Runtime) -> ContextStage` in `zenagent/app/runtime/core.py`
  - `Runtime.guard: ContextPipeline`
  - `Runtime._transform_context(self, messages: list) -> list` delegating to `await self.guard.transform(messages)`
  - `guard_usage_api(guard: object, model: Model | None) -> str` delegating to `guard.effective_usage_api(model_api_of(model))` when present

- [ ] **Step 1: Write failing integration test in `tests/test_app_runtime.py`**

Add two focused tests:
- `test_runtime_guard_mounts_rewind_as_pipeline_stage(runtime_factory)`: asserts `isinstance(runtime.guard, ContextPipeline)` and `len(runtime.guard.stages) == 1`.
- `test_switch_session_to_empty_clears_stale_guard_usage(runtime_factory)`: seeds `runtime.guard` with high `Usage(input=900)` and `last_usage_api="anthropic-messages"`, calls `await runtime.switch_session(None)`, asserts `runtime.guard.last_usage is None` and `runtime.guard.last_usage_api == ""`.

- [ ] **Step 2: Run new tests to verify they fail**

Run: `uv run pytest tests/test_app_runtime.py -k "mounts_rewind_as_pipeline_stage or empty_clears_stale_guard_usage" -v`
Expected: FAIL (`len(runtime.guard.stages)` / `AttributeError: 'ContextGuard' object has no attribute 'stages'`).

- [ ] **Step 3: Wire `ContextPipeline` across all 7 modules**

- `zenagent/app/runtime/core.py`: import `ContextPipeline`, `ContextStage` from `zenagent.context_pipeline` and `usage_api_for_message` from `zenagent.app.support`; annotate `self.guard: ContextPipeline`; add module-level `make_rewind_stage(runtime: Runtime) -> ContextStage` encapsulating `_split_system` + `rewind.transform` + `_persist_rewind_branch` + re-prefixing `system`; replace body of `Runtime._transform_context` with `return await self.guard.transform(messages)`; in `_switch_into` call `self.guard.sync_transcript(messages, resolve_api=lambda msg: usage_api_for_message(msg, self.catalog, self.guard.api))`. Remove `last_request_usage` / `last_usage_api_for` imports from `core.py` if unused.
- `zenagent/app/runtime/assembly.py`: import `ContextPipeline` from `zenagent.context_pipeline`, `make_rewind_stage` from `zenagent.app.runtime.core`, `usage_api_for_message` from `zenagent.app.support`; instantiate `runtime.guard = ContextPipeline(model_window_of(model), api=model_api_of(model), stages=[make_rewind_stage(runtime)])`; in `attach_mid_run_compactor` replace the two manual assignments with `runtime.guard.reset_usage()`; on session resume call `runtime.guard.sync_transcript(runtime.session.messages, resolve_api=lambda msg: usage_api_for_message(msg, runtime.catalog, runtime.guard.api))`. Remove unused `last_request_usage` / `last_usage_api_for` imports if unused.
- `zenagent/app/compaction_chat.py`: replace manual `runtime.guard.last_usage = ...` / `last_usage_api = ...` with `runtime.guard.sync_transcript(runtime.agent.messages, resolve_api=lambda msg: usage_api_for_message(msg, runtime.catalog, runtime.guard.api))` (remove unused `last_request_usage` / `last_usage_api_for` imports).
- `zenagent/app/models.py`: in `apply_model_switch`, call `guard.set_model(model.context_window, model.api)` when `hasattr(guard, "set_model")`, else set `context_window` and `api` attributes; in `clear_model_selection`, call `runtime.guard.set_model(0, "")` when present (fallback to attribute writes).
- `zenagent/app/runtime/provider_reload.py`: in `_reconcile_model_after_reload`, call `runtime.guard.set_model(model_window_of(runtime.model), model_api_of(runtime.model))` when `hasattr(runtime.guard, "set_model")` (else attribute writes).
- `zenagent/app/support.py`: update `guard_usage_api(guard, model)` to call `guard.effective_usage_api(model_api_of(model))` when callable, else fall back to `getattr(guard, "last_usage_api", "") or model_api_of(model)`.
- `zenagent/subagent/runtime.py`: switch import from `zenagent.config.ContextGuard` to `zenagent.context_pipeline.ContextPipeline` and instantiate `guard = ContextPipeline(model.context_window, api=model.api)`.

- [ ] **Step 4: Run targeted tests**

Run:
```bash
uv run pytest tests/test_app_runtime.py tests/test_rewind.py tests/test_app_models.py tests/test_app_chat.py tests/test_runtime_reload_providers.py tests/test_no_default_model.py tests/test_slot_pool.py tests/test_subagent_runtime.py tests/test_layering.py -q
```
Expected: all tests PASS.

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/runtime/core.py zenagent/app/runtime/assembly.py zenagent/app/compaction_chat.py zenagent/app/models.py zenagent/app/runtime/provider_reload.py zenagent/app/support.py zenagent/subagent/runtime.py tests/test_app_runtime.py
git commit -m "refactor(runtime): wire ContextPipeline across runtime, compaction, models, and subagent"
```

---

### Task 4: Update file map docs and run full CI gate

**Files:**
- Modify: `docs/reference/file-map.md`
- Modify (conditional): `docs/architecture/budget.json` (only if `check_shape.py` flags tightened margin > 10)

- [ ] **Step 1: Update `docs/reference/file-map.md`**

Update the “上下文压缩” row from:
`zenagent/app/commands/compact.py`（+ `zenagent/config.py::ContextGuard`）
to:
`zenagent/app/commands/compact.py`（+ `zenagent/context_pipeline.py::ContextPipeline`）

- [ ] **Step 2: Run full Python gate**

Run: `bash scripts/check.sh`
If `check_shape.py` reports stale headroom (> 10 below baseline) on a tracked entry, run `python3 scripts/check_shape.py --update` and re-run `bash scripts/check.sh`.
Expected: exit code 0 across `uv sync`, `ruff`, `mypy` ratchet, `check_shape`, `gen_rpc_ts --check`, `check_worktrees`, and full `pytest`.

- [ ] **Step 3: Commit**

```bash
git add docs/reference/file-map.md
# include docs/architecture/budget.json only if updated
git commit -m "docs: point file-map context entry to ContextPipeline"
```
