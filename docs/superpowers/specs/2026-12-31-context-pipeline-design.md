# ContextPipeline 设计文档

- 日期：2026-12-31
- 状态：待评审
- 范围：纯结构收口（不引入新压缩策略、不改核心循环与协议层契约）

## 1. 意图与背景

目前 ZenAgent 的上下文管理分散在多处小模块中，大方向符合 Harness 最佳实践（不把持久化历史、工作视图和线协议投影揉进同一个上帝类），但缺少一个薄的统一收口层，带来四个现实痛点：

1. **落点分散**：`ContextGuard`、`naive_overflow_prune`、`token_estimate`、`PRUNE_TRIGGER`、`PRUNE_TARGET` 位于 `zenagent/config.py` 末尾，与 `zenagent/context_budget.py`、`zenagent/app/context.py`、`zenagent/app/commands/compact.py` 分散在四处。
2. **预算状态同步靠人工散落修改**：`guard.last_usage` / `guard.last_usage_api` / `guard.context_window` / `guard.api` 的重置或同步散落在 `zenagent/app/runtime/assembly.py`、`zenagent/app/runtime/core.py`、`zenagent/app/compaction_chat.py`、`zenagent/app/models.py`、`zenagent/app/runtime/provider_reload.py`、`zenagent/config.py` 等多处，新增 transcript 变更操作时容易漏改。
3. **token 估算口径不一**：`zenagent/providers/limits.py::estimate_prompt_tokens` 已经包含 CJK 宽字符修正、图片定额与工具参数估算，而 `zenagent/config.py` 内的 `_estimate_chars` 仍使用 `len(json) // 4`，中文场景偏差较大。
4. **主 Agent 与 Subagent 请求变换管道分叉**：主 Agent 在 `Runtime._transform_context` 中手工串联 `rewind` 与 `guard.transform`，Subagent 在 `zenagent/subagent/runtime.py` 中单独挂载 `ContextGuard`，后续新增通用阶段（如旧工具输出微压缩、前缀稳定化）需要两边分别维护。

本设计的目标是用一个**薄的 `ContextPipeline`** 收口预算状态与请求前有序变换阶段，同时保持现有的分层与边界契约不变。

## 2. 目标、非目标与反目标

### 目标（Goals）

1. 新增顶层模块 `zenagent/context_pipeline.py`（与 `zenagent/context_budget.py` 同级），承载：
   - `PRUNE_TRIGGER = 0.85`、`PRUNE_TARGET = 0.70`
   - `ContextStage`
   - `token_estimate`
   - `naive_overflow_prune`
   - `ContextPipeline`
   - 兼容别名 `ContextGuard = ContextPipeline`
2. 在 `zenagent/config.py` 中保留向后兼容 re-export（`ContextGuard`、`ContextPipeline`、`PRUNE_TRIGGER`、`PRUNE_TARGET`、`naive_overflow_prune`、`token_estimate`），确保既有导入与测试不受破坏。
3. 在 `token_estimate` 和 `naive_overflow_prune` 内统一使用 `zenagent.providers.limits.estimate_prompt_tokens`（含 CJK 修正、图片固定 token 估价与工具调用参数估算）。
4. 在 `ContextPipeline` 上提供统一的预算状态 API：`on_event`、`set_model`、`reset_usage`、`sync_transcript`、`effective_usage_api`、`occupancy`，替换各调用点散落的字段直改。
5. 提供显式有序的预裁剪阶段列表 `stages: list[ContextStage]`，在 `transform(messages)` 中先按顺序执行所有 stage（支持同步或异步 callable），再执行 `naive_overflow_prune` 兜底。主 Agent 挂载 `[make_rewind_stage(runtime)]`，Subagent 复用同一 `ContextPipeline`（默认 `stages=[]`）。

### 非目标（Non-Goals）

- 不在本轮加入新的上下文策略（如 micro-compaction、prompt cache 改写、动态文件注入）。
- 不改变 `zenagent/agent/loop.py`、`zenagent/agent/result_budget.py`、`zenagent/providers/history.py`、`zenagent/providers/limits.py` 的行为与职责。
- 不调整 `zenagent/app/` 目录结构（保持 `tests/test_layering.py::test_app_subpackage_layout_is_exact` 通过）。

### 反目标（Anti-Goals）

- **不做大一统 `ContextManager` 上帝类**：不把 `Session` 持久化、LLM 摘要调用、system prompt 拼装或 provider 线协议清洗塞进 `ContextPipeline`。
- **不违反分层与导入无环约束**：`zenagent/context_pipeline.py` 仅依赖下层模块（`zenagent.context_budget`、`zenagent.providers.limits`、`zenagent.types`），绝不依赖 `app/`、`cli/`、`bot/`、`subagent/`、`swarm/`；`python3 scripts/import_graph.py --runtime` 保持 0 环。
- **不突破结构预算与 mypy 棘轮**：不增加 `Runtime` 在 `docs/architecture/budget.json` 中的 `public`/`attrs`/`wmc`；不向 `pyproject.toml` `[tool.mypy.overrides]` 的 `ignore_errors` 新增任何模块。

## 3. 备选方案（Approaches）

| 方案 | 做法 | 权衡 | 结论 |
| --- | --- | --- | --- |
| A：最小迁移 | 只把 `ContextGuard` 和 `naive_overflow_prune` 从 `config.py` 挪出并统一估算器 | 改动最小，但无法消除散落的 `last_usage` 手动重置，也没有统一主/子 Agent 的变换管道 | 不选 |
| B：薄 `ContextPipeline`（选定） | 新增 `zenagent/context_pipeline.py`，提供统一预算状态 API 与可组合 `stages`；`ContextGuard = ContextPipeline` 兼容别名；`config.py` 保留 re-export | 改动克制、零新依赖、不破坏分层，且为后续插入 micro-compaction 等 stage 预留清晰挂点 | **选定** |
| C：大一统 `ContextManager` | 把 `Session`、`compact`、system prompt、`rewind`、裁剪、线协议清洗合进一个类 | 耦合持久化/LLM 调用/协议差异，直接违反 `subagent/ -> app/` 禁止约束与 `check_shape.py` 预算 | 拒绝 |

## 4. 接口设计

### 4.1 `zenagent/context_pipeline.py`

```python
PRUNE_TRIGGER = 0.85
PRUNE_TARGET = 0.70

ContextStage = Callable[[list[Message]], Awaitable[list[Message]] | list[Message]]


def token_estimate(
    messages: list[Message],
    last_usage: Usage | None = None,
    *,
    api: str = "",
) -> int: ...


async def naive_overflow_prune(
    messages: list[Message],
    context_window: int,
    last_usage: Usage | None = None,
    *,
    api: str = "",
) -> list[Message]: ...


@dataclass
class ContextPipeline:
    context_window: int
    last_usage: Usage | None = None
    api: str = ""
    last_usage_api: str = ""
    stages: list[ContextStage] = field(default_factory=list)

    def on_event(self, event: Any) -> None: ...
    def set_model(self, context_window: int, api: str = "") -> None: ...
    def reset_usage(self) -> None: ...
    def sync_transcript(
        self,
        messages: Sequence[Message],
        *,
        resolve_api: Callable[[AssistantMessage], str] | None = None,
    ) -> None: ...
    def effective_usage_api(self, fallback: str = "") -> str: ...
    def occupancy(self, messages: Sequence[Message] = ()) -> int: ...
    async def transform(self, messages: list[Message]) -> list[Message]: ...


ContextGuard = ContextPipeline
```

关键行为约定：

- **`token_estimate`**：当 `last_usage is not None` 时调用 `projected_occupancy(messages, last_usage, api)`；否则调用 `estimate_prompt_tokens(messages)`（替代原 `len(json) // 4`）。
- **`naive_overflow_prune`**：触发阈值与目标比例仍为 `PRUNE_TRIGGER = 0.85` 与 `PRUNE_TARGET = 0.70`；按整轮 / 原子 step 丢弃时扣减也使用 `estimate_prompt_tokens(dropped)`，与触发判定保持同一口径；保留头部 `SystemMessage`、最新轮次以及单轮内的首条 `UserMessage` 锚点，绝不拆散 tool call 与其 tool result。
- **`set_model(context_window, api="")`**：更新 `self.context_window` 与 `self.api`，**保留** `self.last_usage` 与 `self.last_usage_api`，防止跨方言切模型后错误解读上一条真实响应的 cache 字段口径。
- **`reset_usage()`**：将 `self.last_usage = None` 且 `self.last_usage_api = ""`。
- **`on_event(event)`**：`message_end` 且消息为 `AssistantMessage` 时记录 `self.last_usage = event.message.usage` 与 `self.last_usage_api = self.api`；`context_compacted` 时调用 `self.reset_usage()`。
- **`sync_transcript(messages, resolve_api=None)`**：从后往前查找最新一条 `AssistantMessage`：找到则更新 `self.last_usage = msg.usage`、`self.last_usage_api = resolve_api(msg) if resolve_api else self.api`；若 transcript 为空或不含 `AssistantMessage`，则调用 `self.reset_usage()` 清理陈旧值。
- **`effective_usage_api(fallback="")`**：返回 `self.last_usage_api or fallback or self.api`。
- **`occupancy(messages=())`**：返回 `projected_occupancy(list(messages), self.last_usage, self.effective_usage_api())`。
- **`transform(messages)`**：依次执行 `self.stages`（如果返回值是 awaitable 则 `await`），把结果作为下一阶段的输入，最后调用 `naive_overflow_prune(current, self.context_window, self.last_usage, api=self.last_usage_api or self.api)`。

### 4.2 主运行时与 Subagent 接入

- `zenagent/app/runtime/core.py`：
  - 新增模块级工厂函数 `make_rewind_stage(runtime: Runtime) -> ContextStage`，封装原 `_split_system` + `rewind.transform` + `_persist_rewind_branch` + 还原 `SystemMessage` 的逻辑。
  - `Runtime.guard` 类型标注更新为 `ContextPipeline`。
  - `Runtime._transform_context(self, messages)` 精简为 `return await self.guard.transform(messages)`，不给 `Runtime` 增加新属性或复杂度。
  - `Runtime._switch_into` 改用 `self.guard.sync_transcript(messages, resolve_api=...)`。
- `zenagent/app/runtime/assembly.py`：
  - 构造 `ContextPipeline(model_window_of(model), api=model_api_of(model), stages=[make_rewind_stage(runtime)])`。
  - `attach_mid_run_compactor` 中改用 `runtime.guard.reset_usage()`。
  - 恢复会话时改用 `runtime.guard.sync_transcript(runtime.session.messages, resolve_api=...)`。
- `zenagent/app/compaction_chat.py`：
  - 压缩完成后改用 `runtime.guard.sync_transcript(runtime.agent.messages, resolve_api=...)`。
- `zenagent/app/models.py`：
  - `apply_model_switch` 使用 `guard.set_model(model.context_window, model.api)`（兼容无该方法的测试替身回退直接赋值）。
  - `clear_model_selection` 使用 `runtime.guard.set_model(0, "")`。
- `zenagent/app/runtime/provider_reload.py`：
  - `_reconcile_model_after_reload` 使用 `runtime.guard.set_model(model_window_of(runtime.model), model_api_of(runtime.model))`。
- `zenagent/app/support.py`：
  - `guard_usage_api(guard, model)` 在 `guard` 提供 `effective_usage_api` 时委托给 `guard.effective_usage_api(model_api_of(model))`，否则保留原字段读取回退。
- `zenagent/subagent/runtime.py`：
  - 从 `zenagent.context_pipeline` 导入 `ContextPipeline`，在 `construct_child` 中实例化并订阅 `on_event`。

## 5. 留给实现者的小决定

- `zenagent/config.py` 清理迁移后不再使用的导入（如 `projected_occupancy`、`Message`、`Usage`、`AssistantMessage`）以通过 `ruff`。
- `docs/reference/file-map.md` 中“上下文压缩”一行的 `ContextGuard` 引用更新为 `zenagent/context_pipeline.py::ContextPipeline`。
- 仅当 `python3 scripts/check_shape.py` 提示某已登记条目的余量超过 10 时，执行 `python3 scripts/check_shape.py --update` 收紧 `docs/architecture/budget.json`。
