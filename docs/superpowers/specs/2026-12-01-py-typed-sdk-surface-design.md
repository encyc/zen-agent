# Zen Agent Python 类型面（py.typed）设计

日期：2026-12-01
状态：approved（讨论已确认）

## 意图 / 为什么

下游（自研 bot 等）在进程内 `import zenagent` 时，目前**没有任何类型信息**，只能翻源码判断能调什么、传什么。目标是让 `zenagent` / `zenagent.app` 两个门面"开箱即得真实类型提示"，消除"读源码"成本。定位是**一方下游的便利层**，不是冻结的公开契约。

## 目标

- 发布携带 `py.typed`，下游 IDE / Pyright 能拿到签名。
- 两个门面及它们可达的 SDK 模块，注解**为真**（不误导）。
- 现有 mypy gate 永久守住这些模块（不再依赖棘轮豁免）。

## 非目标

- 不做 `.pyi` 存根 / 冻结的 semver 公开契约 / 弃用策略 / breaking-diff CI。
- 不做文档生成流水线；文档可低频滞后。
- 不动 RPC 协议、不动扩展工具协议（本次仅 Python 面）。

## 约束

- py.typed 只是"承诺包里有类型"；真实收益取决于注解真假。
- 这 7 个 SDK 门面模块当前在 mypy 棘轮 `ignore_errors` 里：`app.bootstrap`、`app.chat`、`app.commands`、`app.compact`、`app.runtime`、`app.views`、`types`。移除前任何类型错误都被静默。
- 现有 `[tool.mypy]` 非 strict（`python_version=3.11`、`ignore_missing_imports=true`）——gate 的现实强度以此为准。
- 构建后端为 uv build backend，需确认 `py.typed` 被包含进 wheel。

## 方案（已选，且为唯一合理路径）

`py.typed` + 把 SDK 模块移出棘轮 + 修复由此暴露的 27 个错 + 让 CI 守住。

理由：pi 的"规范感"来自**机制**（声明 + 会失败的检查），Python 的原生对应物就是 py.typed + 现有 mypy gate；不需要新工具、`.pyi` 或文档流水线。

排除：
- **Naive py.typed**（只加标记不动类型）——会把"自信但错误"的提示推给开发者，比没有更差。
- **`.pyi` 冻结契约**——与"快速演进、一方下游、不做兼容"矛盾。

## 复现的证据（gate 视角：共 27 错 / 6 文件）

按"移除棘轮豁免后现有 gate 的视角"复现：

| 文件 | 错误数 |
|---|---|
| `zenagent/app/views.py` | 13 |
| `zenagent/app/bootstrap.py` | 6 |
| `zenagent/app/chat.py` | 4 |
| `zenagent/types.py` | 2 |
| `zenagent/app/compact.py` | 1 |
| `zenagent/app/commands.py` | 1 |
| `zenagent/app/runtime.py` | 0（在棘轮里但干净） |

## 实施步骤

1. 新增 `zenagent/py.typed`（空文件），确认打包进 wheel。
2. `pyproject.toml`：从 67 模块 override 列表删除上述 7 行（6 个有错 + runtime）。
3. 修复 27 个错，分两类：
   - **机械注解类**：可选性收窄（`X | None` 取值后再用）、`list` 不变性（改用 `Sequence` 或精确注解）、`object` 取属性需精确类型、多余 return 等。
   - **语义 / 疑似 bug 类**（需决策、可能改变行为）：
     - `settle_tool_status`（`views.py:351`）返回精确 `Literal`（覆盖 `status` 的 5 值），一并修 `views.py:393/475/652`。
     - `gate=broker`（`bootstrap.py:449`）对 `gate: PermissionGate | None`（`runtime.py:367`）：让 `PermissionBroker` 真正满足 `PermissionGate`，或修正签名。
     - `chat.py:133-134` 对 `ToolCallView` 取 `.text`（它并无此属性）：确认是否真 bug 并修正。
4. 验证：`mypy zenagent` 全绿（这些模块不再 override）；既有测试绿；打包后 wheel 内含 `py.typed`。

## 遗留 / builder 自定

- 两条过期 `PROTOCOL_VERSION=3` 文档（`docs/architecture.md:68`、`docs/guide/rpc-sdk.md:24`）本次可不动，低频补。
- 27 个错的具体修法由实施者定，但**不得以放宽棘轮 / 加 `ignore` 注释的方式"消错"**——这是本次的核心约束。
