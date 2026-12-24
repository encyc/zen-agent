# MCP 项目级作用域与开关 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让每个项目独立决定哪些 MCP server 启用（开关）、每条定义属于全局还是本项目（作用域移动），并把改动即时应用到运行中的会话；同时落地已批准的 prompt 护栏（P1–P8）与 opencode-go 的 thinking 回传。

**Architecture:** 在 `zenagent/mcp/config.py` 增加"本项目启停"状态（`~/.zenagent/projects/<key>/mcp_state.json` 的 `disabled` 名单，缺省全开）与作用域移动；`plugin_wiring._load_runtime_mcp` 装配时过滤；RPC 增加 `mcp.toggle` / `mcp.scope` 并让所有变更走 `_apply_or_defer()`；Desktop `McpSettings` 每行加开关与作用域按钮。

**Tech Stack:** Python 3.11+（标准库）、pytest、mypy、ruff；React + TypeScript + CSS Modules；RPC 线协议生成（`scripts/gen_rpc_ts.py`）。

**Spec:** `docs/superpowers/specs/2026-12-24-mcp-project-scope-design.md`

## Global Constraints

- `zenagent/mcp/` 不得导入 `zenagent.app` 或 `zenagent.cli`（`tests/test_layering.py`）。
- 新增 Python 模块/函数必须过 `uv run mypy zenagent` 与 `uv run ruff check .`；`scripts/check_shape.py` 的复杂度上限 30（`ops_skills._mcp` 当前 28 → 必须拆方法）。
- 改 `zenagent/cli/rpc/protocol/` 后必须 `uv run python scripts/gen_rpc_ts.py` 重新生成 `desktop/src/rpc/wire.gen.ts`。
- `mcp_state.json` 原子写、权限 `0600`；缺文件/坏文件按"空集（全开）"处理。
- 缺省（没有 `mcp_state.json`）行为与今天一致；`--mcp-file PATH` 不吃本项目 disabled。
- 项目层定义（含移动到项目层）要在 `mcp_trust.json` 记 trust，否则运行时被扣留。
- Desktop 文案中英成对（`desktop/tests/i18nKeys.test.ts`），样式过 7 项 lint（`bash scripts/check-desktop.sh`）。
- 改 prompt block 后跑 `uv run python scripts/prompt_goldens.py` 重生 golden 并 `--check`。
- 现有门禁全绿：`bash scripts/check.sh`、`bash scripts/check-desktop.sh`。

## Review Focus

- **停用的 server 仍要出现在 `mcp list` 里**（带 `enabled:false`），只是装配时被过滤——不能从列表消失。
- **坏掉的 `mcp_state.json`**（非 JSON、`disabled` 不是字符串数组）按空集处理，不能让会话起不来。
- **`--mcp-file`** 给的显式文件不吃本项目 disabled。
- **移到项目层**的 server 立即被 trust（否则用户点了开关，下一次会话它却被扣留）；反方向的移动要把源层条目删掉并保留目标层旧条目的覆盖语义。
- **`mcp.toggle` / `mcp.scope` 的未知 name** 必须报错且不写盘。

---

## File Structure

| 文件 | 责任 |
|---|---|
| `zenagent/mcp/config.py` | 项目启停状态读写、`filter_disabled`、`move_mcp_server` |
| `zenagent/app/runtime/plugin_wiring.py` | `_load_runtime_mcp` 里应用 disabled 过滤 |
| `zenagent/cli/rpc/protocol/_views.py` / `_chat.py` | `McpServerRow.enabled`、`McpToggleRequest`、`McpScopeRequest`、两个新 op |
| `zenagent/cli/rpc/ops_skills.py` | 拆 `_mcp` 方法；`_mcp_toggle` / `_mcp_scope`；变更后 `_apply_or_defer`；`add`/`scope` 到项目层记 trust |
| `desktop/src/rpc/wire.gen.ts` | 生成物（不手改） |
| `desktop/src/state/appTypes.ts` / `catalogSlice.ts` | `setMcpEnabled` / `moveMcpServer` 两个 action |
| `desktop/src/ui/pages/McpSettings.tsx` / `McpSettings.module.css` | 每行开关 + 作用域按钮 |
| `desktop/src/i18n/messages-settings.ts` | 新文案（中英） |
| `desktop/src/dev/bridgeSettings.ts` | e2e dev bridge 的 `enabled` 字段 + toggle/scope |
| `docs/guide/mcp.md` | 新语义说明 |
| `docs/superpowers/specs/2026-12-24-prompt-guardrails-design.md` | P1–P8 + thinking 回传的短 spec |
| `zenagent/prompts/blocks/system/tool_policy.md` / `tool_policy_todo.md` | P1/P2/P4/P5/P6 / P3 |
| `zenagent/prompts/spec.py` / `zenagent/prompts/CHANGELOG.md` | 预算 + 版本 + 变更记录 |
| `tests/golden/prompts/*` | `scripts/prompt_goldens.py` 重生 |
| `zenagent/catalog.yaml` | opencode-go 两个 deepseek 模型加 `requires_reasoning_content_on_assistant: true` |
| `AGENTS.md` | P8：开头加一句"参考手册，按需查阅" |

---

### Task 1: 项目级启停状态与作用域移动（`zenagent/mcp/config.py`）

**Files:**
- Modify: `zenagent/mcp/config.py`
- Test: `tests/test_mcp_project_scope.py`（新）

**Interfaces:**
- Produces:
  - `project_state_path(cwd: Path | None = None) -> Path`
  - `load_project_disabled(cwd: Path | None = None) -> set[str]`
  - `set_project_enabled(name: str, enabled: bool, cwd: Path | None = None) -> None`
  - `filter_disabled(configs: dict[str, McpServerConfig], cwd: Path | None = None) -> dict[str, McpServerConfig]`
  - `move_mcp_server(name: str, target_layer: str, cwd: Path | None = None) -> Path`

- [ ] **Step 1: 写失败测试** `tests/test_mcp_project_scope.py`（fixture 参照 `tests/test_mcp_trust.py` 的 `isolated`：把 `zenagent.mcp.config.project_dir` 打到 `tmp_path/"state"`，`Path.home` 打到 `tmp_path/"home"`）
  - `load_project_disabled` 缺文件 → `set()`；坏 JSON / `disabled` 非数组 / 非字符串项 → `set()`。
  - `set_project_enabled("a", False)` → 文件含 `{"disabled": ["a"]}`、权限 `0600`；再 `set_project_enabled("a", True)` → 空列表。
  - `filter_disabled({"a": cfg, "b": cfg})` 在 disabled={"a"} 下只留 `b`，且不改入参 dict。
  - `move_mcp_server("x", "project")`：全局层有 x → 项目层出现同一条 payload、全局层删除 x、`load_trusted(cwd=...)` 含 x。
  - `move_mcp_server("x", "global")`：只在项目层有 → 写全局、项目层删、无 trust 变化。
  - 项目层覆盖全局时 move 到 global → 全局被项目层那条覆盖，项目层删掉。
  - 不存在的 name → `ValueError`。
- [ ] **Step 2: 跑 `uv run pytest tests/test_mcp_project_scope.py -q` 确认失败（ImportError/AttributeError）**
- [ ] **Step 3: 实现**

```python
def project_state_path(cwd: Path | None = None) -> Path:
    return project.project_dir(cwd=cwd) / "mcp_state.json"

def load_project_disabled(cwd: Path | None = None) -> set[str]:
    """本项目的停用名单。坏文件按空集（与今天一样全开），不炸启动。"""
    ...

def set_project_enabled(name: str, enabled: bool, cwd: Path | None = None) -> None:
    """写 disabled 名单（原子写，0600）。enabled=False -> 加进名单。"""
    ...

def filter_disabled(configs, cwd=None):
    disabled = load_project_disabled(cwd)
    if not disabled:
        return dict(configs)
    return {name: cfg for name, cfg in configs.items() if name not in disabled}

def move_mcp_server(name: str, target_layer: str, cwd: Path | None = None) -> Path:
    """把 name 的有效定义（项目层优先）挪到 target_layer；写到项目层同时记 trust。"""
```

`_write_layer`（已有）可直接用于 `mcp_state.json` 的原子写。`__all__` 补 5 个名字。

- [ ] **Step 4: 跑 `uv run pytest tests/test_mcp_project_scope.py tests/test_mcp_trust.py -q`，全绿**
- [ ] **Step 5: commit**（`feat(mcp): per-project disabled list and scope move in mcp config`）

---

### Task 2: 装配过滤（`zenagent/app/runtime/plugin_wiring.py`）

**Files:**
- Modify: `zenagent/app/runtime/plugin_wiring.py`
- Test: `tests/test_mcp_project_scope.py`（追加）

**Interfaces:**
- Consumes: `filter_disabled`（Task 1）

- [ ] **Step 1: 加失败测试**：`_load_runtime_mcp(runtime, None)` 在 `mcp_state.json` 停掉一个全局 server 后不再返回它；`--mcp-file` 显式文件时 disabled 无效（用 monkeypatch `load_mcp_config` 简化，或走真文件）。
- [ ] **Step 2: 实现**：`_load_runtime_mcp` 里 `if mcp_file is None:` 的 trust 扣留之后追加 `configs = filter_disabled(configs, cwd=runtime.root)`。
- [ ] **Step 3: `uv run pytest tests/test_mcp_project_scope.py tests/test_mcp_servers_allow.py tests/test_mcp_boot.py -q` 全绿**
- [ ] **Step 4: commit**

---

### Task 3: RPC 线协议（protocol + 重新生成 TS）

**Files:**
- Modify: `zenagent/cli/rpc/protocol/_views.py`, `zenagent/cli/rpc/protocol/_chat.py`
- Regenerate: `desktop/src/rpc/wire.gen.ts`
- Test: `tests/test_rpc_protocol.py`（既有校验自动覆盖）

**Interfaces:**
- Produces: `McpServerRow.enabled: bool`；`McpToggleRequest{name: required, enabled: required}`；`McpScopeRequest{name: required, layer: required}`；`mcp.toggle` / `mcp.scope` 输出 `{servers, builtin, problem, apply_pending}`；`add`/`remove` 输出追加 `apply_pending`。

- [ ] **Step 1: 改 `_views.py`**：`McpServerRow` 加 `"enabled": Field(BOOL)`。
- [ ] **Step 2: 改 `_chat.py`**：两个 Request 类（字段不得叫 `id`/`type`），`"toggle"` / `"scope"` 两个 `OpSpec`（输出同 add/remove 形状 + `apply_pending`；add/remove 输出也补 `apply_pending`）。
- [ ] **Step 3: `uv run python scripts/gen_rpc_ts.py` 并确认 diff 只在 `wire.gen.ts`**
- [ ] **Step 4: `uv run pytest tests/test_rpc_protocol.py tests/test_rpc_contract.py -q`**
- [ ] **Step 5: commit**

---

### Task 4: RPC Handler（`zenagent/cli/rpc/ops_skills.py`）

**Files:**
- Modify: `zenagent/cli/rpc/ops_skills.py`
- Test: `tests/test_mcp_rpc.py`

**Interfaces:**
- Consumes: Task 1 的 `load_project_disabled` / `set_project_enabled` / `move_mcp_server`；Task 3 的 ops。

- [ ] **Step 1: 失败测试**（`tests/test_mcp_rpc.py` 追加）：
  - `list` 行含 `enabled`（默认 True；`set_project_enabled("alpha", False)` 后为 False）。
  - `mcp.toggle` `{"name":"alpha","enabled":false}` → ok，响应 `servers` 里 alpha `enabled` False，盘上 `mcp_state.json` 有 alpha；未知 name → error。
  - `mcp.scope` `{"name":"x","layer":"project"}` → 响应行 source=project；`load_trusted` 含 x；未知 name → error。
  - `add layer=project` 之后 `load_trusted(cwd=...)` 含该 name。
- [ ] **Step 2: 实现**：把 `_mcp` 的 add/remove/test 分支拆成 `_mcp_add` / `_mcp_remove` / `_mcp_test`，新增 `_mcp_toggle` / `_mcp_scope`；`_mcp` 只做分发（每个方法独立 keep cx ≤ 30）。`_mcp_rows` 加 `"enabled"`。`_mcp_result(request_id, pending=None)` 在 `pending is not None` 时加 `apply_pending`。变更操作调 `_apply_or_defer`（`getattr` 容错）。`_mcp_add` 目标层是 project 时 `trust_project_server(name, cwd=self.root)`。
- [ ] **Step 3: `uv run pytest tests/test_mcp_rpc.py -q`**
- [ ] **Step 4: `python3 scripts/check_shape.py` 确认 ok；commit**

---

### Task 5: Desktop MCP 设置页控件

**Files:**
- Modify: `desktop/src/state/appTypes.ts`, `desktop/src/state/catalogSlice.ts`, `desktop/src/ui/pages/McpSettings.tsx`, `desktop/src/ui/pages/McpSettings.module.css`, `desktop/src/i18n/messages-settings.ts`, `desktop/src/dev/bridgeSettings.ts`
- Test: `desktop/e2e/settings.spec.ts`（追加一个 mcp 开关/作用域用例）、`desktop/tests/*.test.ts`（如 slice 可测）

**Interfaces:**
- Consumes: `mcp.toggle` / `mcp.scope`（Task 3/4），`McpServerRow.enabled`。

- [ ] **Step 1: 写失败 e2e/单测**（`settings.spec.ts` 新 test：点 `[data-server="filesystem"]` 的开关 → dev bridge `calls` 里出现 `{type:'mcp', op:'toggle', name:'filesystem', enabled:false}`；点「移入本项目」→ `{op:'scope', name:'filesystem', layer:'project'}`）。
- [ ] **Step 2: 实现**：
  - `appTypes.ts`：加 `setMcpEnabled(name, enabled)`、`moveMcpServer(name, layer)`。
  - `catalogSlice.ts`：两 action；`ok` 时用响应 `servers` 刷 `useMcpStore`（有 `apply_pending` 时保持现状即可）。
  - `McpSettings.tsx` `McpRow`：开关按钮（`role="switch"`，`aria-checked={row.enabled}`，文案 `settings.mcpEnable` / `settings.mcpDisable`）；`row.enabled === false` 时状态文案用 `settings.mcpStateDisabled`；作用域按钮（`source === 'global'` → 「移入本项目」；`source === 'project'` → 「设为全局」；移到 project 且 `env_keys.length || header_keys.length` 时先 armed 一次、显示 `settings.mcpMoveConfirm` 再发）。
  - `messages-settings.ts` 中英各加 7 个 key（`settings.mcpEnable`、`settings.mcpDisable`、`settings.mcpStateDisabled`、`settings.mcpMoveToProject`、`settings.mcpMoveToGlobal`、`settings.mcpMoveConfirm`、`settings.mcpToggleFailed`、`settings.mcpMoveFailed`）。
  - `bridgeSettings.ts`：默认行加 `enabled: true`（filesystem）/ `enabled: true`（docs）；新增 toggle（改行 `enabled` 并记录 call）/ scope（改行 `source`/`overrides_global`）；add 的新行带 `enabled: true`。
  - CSS 用现有 `css.action` 等类，不新增设计 token。
- [ ] **Step 3: `bash scripts/check-desktop.sh`（可先 `--with-e2e` 局部）全绿**
- [ ] **Step 4: commit**

---

### Task 6: 文档

- [ ] **Step 1: `docs/guide/mcp.md` 补「项目级开关与作用域」一节**（`mcp_state.json` 位置与语义、缺文件全开、`--mcp-file` 例外、移动定义与凭据警告、trust 自动记录）。
- [ ] **Step 2: commit**

---

### Task 7: Prompt 护栏 P1–P6（`tool_policy.md` / `tool_policy_todo.md`）

**Files:**
- Modify: `zenagent/prompts/blocks/system/tool_policy.md`, `tool_policy_todo.md`, `zenagent/prompts/spec.py`, `zenagent/prompts/CHANGELOG.md`, `tests/test_todo.py`
- Regenerate: `tests/golden/prompts/*`（`uv run python scripts/prompt_goldens.py`）

**新增/改写文案：**

`tool_policy.md` 每行一条（保持 `- 标签: ...` 风格）：

```
- Exploration: never guess file contents; read or grep the code before changing it — only what you need to choose the change, then act or report.
- Act: when you already know enough to act, act — do not re-open a decision whose evidence has not changed.
- Decide: before a multi-step change, record what you chose and rejected (and why) in todo or the plan, and follow that record instead of re-deriving.
- Ask: when the request leaves a real fork, ask once with a recommended option; if you reverse a decision, name the new evidence that changed it.
```

`tool_policy_todo.md`（P3）：

```
- Todo: before your first tool call for a task with 3+ steps, call todo with the plan, keep it current, and address tasks by their exact content (start/done/block as you go).
```

- [ ] **Step 1: 改 prompt 文件 + `spec.py`（`PROMPT_VERSION` → `2026-12-24.1`；`system.tool_policy` budget 860 → 1250；`tool_policy_todo` budget 220 → 240）**
- [ ] **Step 2: `tests/test_todo.py::test_system_prompt_stays_compact` 上限 224 → 310（带注释），重跑该测试**
- [ ] **Step 3: `uv run python scripts/prompt_goldens.py` 重生 golden；`uv run python scripts/prompt_goldens.py --check` → exit 0**
- [ ] **Step 4: `uv run pytest tests/test_todo.py tests/test_prompts_budget.py tests/test_prompt_goldens_capture.py -q`**
- [ ] **Step 5: `zenagent/prompts/CHANGELOG.md` 记一条；commit**

---

### Task 8: P7 技能索引瘦身

**Files:**
- Modify: `zenagent/skills.py`（`DEFAULT_DESCRIPTION_CHARS 90 → 60`）、`zenagent/limits.py`（`description_chars` default 90 → 60，min 32 不动）、`desktop/src/dev/bridgeSettings.ts`（limits 表 90 → 60）
- Regenerate goldens（skill entries 里用到 routing_hint）

- [ ] **Step 1: 失败测试**：在 `tests/test_skills*.py`（找现有 skills 测试文件）加 `routing_hint(desc)` 默认 budget 不超过 60 字符的断言（`len(hint) <= 60`）。
- [ ] **Step 2: 改默认值 → 跑 pytest → 重生 golden → `--check`**
- [ ] **Step 3: commit**

（如果 60 会把 trigger 子句挤没，取 70。测量后定。）

---

### Task 9: P2 的 thinking 回传 + P8 AGENTS.md

**Files:**
- Modify: `zenagent/catalog.yaml`、`tests/test_catalog.py`、`AGENTS.md`

- [ ] **Step 1: catalog**：`opencode-go` 的 `deepseek-v4-pro`、`deepseek-v4.1-flash` 各加

```yaml
        compat:
          requires_reasoning_content_on_assistant: true   # live probe 2026-12-24: gateway counts it on tool-call assistant turns
```

  并把 `test_opencode_go_multi_protocol_gateway` 里对这两个模型的 `compat == CompatFlags()` 断言改成 `compat.requires_reasoning_content_on_assistant is True`（`glm-5.3` 仍断言全默认）。
- [ ] **Step 2: 新测试**：`resolve_model_ref(load_catalog(), "opencode-go/deepseek-v4.1-flash")` 下一条带 thinking 的历史 assistant 消息在 `to_request_messages(...)` 中产出 `reasoning_content`。
- [ ] **Step 3: `AGENTS.md` 开头加一行**：「本文是参考手册，按需查阅对应小节，不必在开工前逐条核对。」（P8）
- [ ] **Step 4: `uv run pytest tests/test_catalog.py tests/test_openai_request.py tests/test_config.py -q`；commit**

---

### Task 10: 收官门禁

- [ ] **Step 1: `bash scripts/check.sh`**
- [ ] **Step 2: `bash scripts/check-desktop.sh`**
- [ ] **Step 3: 必要时 `python3 scripts/check_worktrees.py --apply`；commit 剩余文档**
