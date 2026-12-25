# Lean-by-default Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make a default `zen` session as terse as `pi` — one-line tool docs, no mandated process ritual, slim MCP schemas, quiet startup — with budgets that only ratchet down.

**Architecture:** All prompt slimming happens at two seams that already exist: the prompt text blocks (`zenagent/prompts/`) and the single place the model-visible tool list is finalised (`zenagent/app/runtime/skills_recompose.py::recompose`). MCP schema slimming is a pure transformation in a new leaf module applied in `McpManager._make_tool`. Nothing in the kernel loop, event protocol or session file format changes.

**Tech Stack:** Python 3.11+ (3.15 dev), pytest, `uv run`. No new dependency.

**Spec:** `docs/superpowers/specs/2026-12-25-lean-default-design.md`

## Global Constraints

- 内核默认依赖只有 `httpx`；不得新增依赖。
- 分层：`prompts/` 与 `mcp/slim.py` 不得 import `app/` 或 `cli/`；`mcp/slim.py` 只依赖标准库。
- 工具协议类型只从 `zenagent/agent/protocol.py` 导入（`AgentTool`、`ToolResultAgent`）。
- 每个门禁常量"只许降、不许涨"；预算改动必须写进 `CHANGELOG.md` 并抬 `PROMPT_VERSION`。
- 改 `zenagent/prompts/blocks/**` 或 `spec.py` 的预算/顺序后，必须 `uv run python scripts/prompt_goldens.py` 重生 golden，并确认 `uv run python scripts/prompt_goldens.py --check` 通过。
- Mypy 棘轮：不新增 `[tool.mypy.overrides] ignore_errors` 条目；新模块自身零错误。
- 形状预算（`scripts/check_shape.py`）：不新增超阈类/函数；`recompose` 已接近形状阈值，裁剪逻辑必须放在新模块里，不要在 `recompose` 里内联 20 行。
- 每次任务收尾跑 `uv run pytest tests/test_prompts_budget.py tests/test_prompts_golden.py tests/test_prompts_tools.py -q`；整分支收尾跑 `bash scripts/check.sh`。
- 提交信息用 `feat:`/`refactor:`/`chore:` 前缀，一个任务一个提交；不要 `git add -A`（同机其它会话/分支的在途改动会被扫走）。

## Review Focus

- **一句话描述丢掉操作性契约的工具** → `read_file`/`write_file`/`edit_file`（先读后写闸门）、`bash`（不要 `cd` 前缀）、`subagent`（`tier` 三档、省略 `model` 继承）、`ask`（只在真分叉时问）、`todo`（记录选择与否决）。每条 snippet 必须留下"何时用/最关键约束"那一句，测试逐条断言关键词。
- **MCP schema 截断后参数写错** → 保留 `required` / 属性名 / `type` / `enum` / `default` / `additionalProperties`；只截 `description`、删 `examples`。对含 `$defs`/`$ref` 的嵌套 schema 递归处理且不成环死循环。
- **`input_schema` 原件被就地改坏** → 校验读取的是瘦身后的 `AgentTool.parameters`，所以结构契约与属性名（含名为 `example` 的属性及 `default`/`const` 字面值）必须完整保留；同时不就地改写 `input_schema` 原件以便 `ZENAGENT_TOOL_DOCS=full` 还原（测试断言原 dict 深比较未变）。
- **`ZENAGENT_TOOL_DOCS=full` 下有 3 个以上工具仍被截** → 环境变量在 `recompose` 调用点读取，测试用 monkeypatch 验证 full 模式完全等长还原。
- **恢复旧会话 / `/model` 切换 / MCP 后到工具** 时工具列表被重算成"非 slim" → 这三条都走 `recompose`，测试至少覆盖一条（`refresh_mcp`）。
- **`wait_mcp` 加超时后 MCP 工具在首轮缺失** → 已连上的健康 server 必须在 `apply_mcp_tools` 中按 `connected_names` 增量挂载；卡住的 server 在本次 headless 一次性运行中跳过并在退出时关闭，**不得**打印 30 秒等待、也不得 `is_error`。

---

### Task 1: 一行工具描述（slim roster）

**Files:**
- Create: `zenagent/prompts/lean.py`
- Modify: `zenagent/app/runtime/skills_recompose.py`（`recompose` ends at `runtime._base_tools = list(active)`，约 316-330 行）
- Test: `tests/test_prompts_lean.py`

**Interfaces:**
- Produces（Task 2/6 会用到）:
  - `SNIPPETS: dict[str, str]`
  - `def docs_mode() -> str`（读 `os.environ.get("ZENAGENT_TOOL_DOCS", "lean")`，返回 `"lean" | "full"`）
  - `def first_sentence(text: str, limit: int = 140) -> str`
  - `def lean_description(name: str, description: str) -> str`
  - `def lean_tools(tools: Sequence[AgentTool]) -> list[AgentTool]`

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_prompts_lean.py
from __future__ import annotations

from dataclasses import replace

from prompt_fixtures import golden_tools

from zenagent.agent.protocol import AgentTool
from zenagent.prompts.lean import SNIPPETS, first_sentence, lean_description, lean_tools
from zenagent.prompts.spec import TOOL_BLOCK_NAMES


def test_every_builtin_tool_has_a_snippet() -> None:
    assert set(TOOL_BLOCK_NAMES) <= set(SNIPPETS)


def test_snippets_are_one_terse_line() -> None:
    for name, text in SNIPPETS.items():
        assert "\n" not in text, name
        assert 10 <= len(text) <= 140, (name, len(text))


def test_snippets_keep_the_operative_clause() -> None:
    assert "read" in SNIPPETS["read_file"].lower()
    assert "read" in SNIPPETS["write_file"].lower()  # read-before-write gate
    assert "tier" in SNIPPETS["subagent"].lower()


def test_first_sentence_handles_chinese_and_caps() -> None:
    assert first_sentence("第一句。第二句。", limit=140) == "第一句。"
    assert len(first_sentence("x" * 400, limit=140)) == 140
    assert first_sentence("短", limit=140) == "短"


def test_lean_tools_only_changes_description() -> None:
    tools = golden_tools()
    slim = lean_tools(tools)
    assert [t.name for t in slim] == [t.name for t in tools]
    for before, after in zip(tools, slim):
        assert after.parameters is before.parameters
        assert after.execute is before.execute
        assert len(after.description) <= 140
        if before.name in SNIPPETS:
            assert after.description == SNIPPETS[before.name]


def test_unknown_tool_falls_back_to_first_sentence() -> None:
    tool = AgentTool(name="mcp__x__y", description="第一句。" + "长" * 400, parameters={})
    assert lean_tools([tool])[0].description == first_sentence(tool.description, 140)


def test_full_mode_is_verbatim(monkeypatch) -> None:
    monkeypatch.setenv("ZENAGENT_TOOL_DOCS", "full")
    tools = golden_tools()
    assert [t.description for t in lean_tools(tools)] == [t.description for t in tools]
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/test_prompts_lean.py -q` → `ModuleNotFoundError: zenagent.prompts.lean`。

- [ ] **Step 3: 实现**

`zenagent/prompts/lean.py`：`SNIPPETS` 29 条（覆盖 `TOOL_BLOCK_NAMES` 全部名字，每条一行 ≤140 字符，含"何时用 + 最关键约束"）；`first_sentence` 按 `。`/`.`/`；` 切第一句再按 `limit` 硬截；`lean_description(name, description)` 先查 `SNIPPETS` 再退 `first_sentence`；`lean_tools` 用 `dataclasses.replace(tool, description=...)`（`AgentTool` 是 dataclass）且 `docs_mode() == "full"` 时 `return list(tools)`。

`skills_recompose.recompose` 里 `active = runtime.tool_registry.active()` 之后、`runtime._base_tools` 赋值之前插一行：

```python
    active = lean_tools(list(active))
```

同文件 `_custom_tools is not None` 的早返回分支（`tools = [*runtime._custom_tools, *runtime._extension_tools]`）也套一层 `lean_tools`，两条路径不能一个裁一个不裁。

（`skills_recompose` 已 import 了同包模块，新 import 放文件顶部；确认 `tests/test_layering.py -q` 仍绿。）

同时在 `tests/test_skills_recompose_layout.py` 追加一条：拿该文件现有的 recompose 夹具跑一次后，`runtime.agent.tools` 里每个工具的 `len(tool.description) <= 140`——证明裁剪点在 `recompose` 里（恢复旧会话、切模型、MCP 后到工具都经过它），而不是某处一次性的。

- [ ] **Step 4: 跑测试确认通过** — `uv run pytest tests/test_prompts_lean.py tests/test_prompts_budget.py tests/test_layering.py -q`。

- [ ] **Step 5: Commit**

```bash
git add zenagent/prompts/lean.py zenagent/app/runtime/skills_recompose.py tests/test_prompts_lean.py
git commit -m "feat: one-line tool descriptions by default (ZENAGENT_TOOL_DOCS=full restores blocks)"
```

---

### Task 2: 删掉强制的流程仪式（system 块）

**Files:**
- Modify: `zenagent/prompts/blocks/system/closing.md`、`system/tool_policy.md`、`system/tool_policy_todo.md`
- Modify: `zenagent/prompts/spec.py`（`budget_chars`、`SYSTEM_BLOCK_ORDER`、`PROMPT_VERSION`）、`zenagent/prompts/__init__.py`（`_render_system` 去掉 `system.tool_policy_todo` 分支）
- Modify: `tests/golden/prompts/**`（重生）、`tests/test_todo.py`（词数上限）
- Test: `tests/test_prompts_budget.py`

**Interfaces:**
- Consumes: `zenagent/prompts/spec.py` 的 `SYSTEM_BLOCK_ORDER`（仍是 tuple，只是变短）。
- Produces: `SYSTEM_BLOCK_ORDER == ("system.identity", "system.environment", "system.tool_policy", "system.tool_policy_parallel", "system.subagent_router", "system.closing")`；`system.tool_policy_todo` 的 `BlockSpec` 保留在 `BLOCKS` 里但不再被排序（`tests/test_prompts_registry.py` 若断言"每个 block 都在某处被用"就把该断言改为允许未排序的 optional 块）。

- [ ] **Step 1: 写失败的测试**（追加到 `tests/test_prompts_budget.py`）

```python
def test_no_mandated_process_ritual_in_system_prompt() -> None:
    from prompt_fixtures import CONFIGS, CWD
    from zenagent.prompts import PromptContext, compose_system

    cfg = CONFIGS["default-11"]
    text = compose_system(
        PromptContext(cwd=CWD, tool_names=cfg.tool_names, mode=cfg.mode)
    ).text
    for banned in ("Decide:", "Ask:", "Delegation:", "call todo with the plan"):
        assert banned not in text, banned
    assert "Be concise in your responses." in text
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/test_prompts_budget.py::test_no_mandated_process_ritual_in_system_prompt -q` → 断言命中 `Decide:`。

- [ ] **Step 3: 改文本与预算**

- `closing.md` 全文：`Be concise in your responses.`
- `tool_policy.md` 全文（两行）：

```
Tool policy:
- Specialized: use read_file, read_image, list_dir, glob, grep, web_search and fetch instead of shell equivalents.
- General: use bash only when no specialized tool fits.
```

- `tool_policy_todo.md`：保留文件不改内容，从 `SYSTEM_BLOCK_ORDER` 里移除；`prompts/__init__.py::_render_system` 删掉 `if block_id == "system.tool_policy_todo" ... continue` 分支。
- `spec.py`：`system.tool_policy.budget_chars` 1320→220、`system.closing.budget_chars` 100→40、`PROMPT_VERSION` → `"2026-12-25.1"`；改 `SYSTEM_BLOCK_ORDER`；`tests/test_todo.py` 里那条词数上限按新文本下调（约 320→120，按实际值写）。
- 重生 golden：`uv run python scripts/prompt_goldens.py`，再看 `uv run python scripts/prompt_goldens.py --check`。

- [ ] **Step 4: 跑测试确认通过** — `uv run pytest tests/test_prompts_budget.py tests/test_prompts_golden.py tests/test_prompts_compose.py tests/test_todo.py tests/test_prompts_registry.py -q`。

- [ ] **Step 5: Commit**

```bash
git add zenagent/prompts zenagent/prompts/spec.py tests/golden tests/test_prompts_budget.py tests/test_todo.py tests/test_prompts_registry.py
git commit -m "feat(prompt): drop mandated process ritual; close with a Pi-style one-liner"
```

---

### Task 3: MCP 描述与 schema 瘦身

**Files:**
- Create: `zenagent/mcp/slim.py`
- Modify: `zenagent/mcp/manager.py`（`_make_tool`，258 行起：`description=f"[{server_name}] {description}"` 与 `parameters=tool.input_schema`）
- Test: `tests/test_mcp_slim.py`

**Interfaces:**
- Produces: `def slim_description(text: str, limit: int = 140) -> str`、`def slim_schema(schema: dict, limit: int = 160) -> dict`（纯函数，返回新对象，不就地改）。
- Consumes: `McpManager._make_tool` 只改两处赋值：`description=f"[{server_name}] {slim_description(tool.description)}"`，`parameters=slim_schema(tool.input_schema)`。

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_mcp_slim.py
from __future__ import annotations

import json

from zenagent.mcp.slim import slim_description, slim_schema


def _huge_schema() -> dict:
    return {
        "type": "object",
        "description": "顶层说明" * 200,
        "required": ["nodeId"],
        "properties": {
            "nodeId": {"type": "string", "description": "节点标识" * 200},
            "mode": {"type": "string", "enum": ["overwrite", "append"], "description": "模式" * 200},
        },
        "$defs": {"x": {"type": "object", "properties": {"a": {"type": "string", "description": "长" * 500}}}},
    }


def test_slim_description_caps_and_keeps_first_sentence() -> None:
    assert slim_description("第一句。第二句" + "长" * 500) == "第一句。"
    assert len(slim_description("x" * 400, limit=140)) == 140


def test_slim_schema_keeps_contract_and_caps_prose() -> None:
    orig = _huge_schema()
    before = json.dumps(orig, sort_keys=True)
    slim = slim_schema(orig)
    assert json.dumps(orig, sort_keys=True) == before  # 未就地改
    assert slim["required"] == ["nodeId"]
    assert set(slim["properties"]) == {"nodeId", "mode"}
    assert slim["properties"]["mode"]["enum"] == ["overwrite", "append"]
    assert slim["properties"]["mode"]["type"] == "string"
    for key in ("description",):
        assert len(slim.get(key, "")) <= 160
    assert len(slim["properties"]["nodeId"]["description"]) <= 160


def test_slim_schema_total_size_drops_by_an_order_of_magnitude() -> None:
    slim = slim_schema(_huge_schema())
    assert len(json.dumps(slim, ensure_ascii=False)) < len(json.dumps(_huge_schema(), ensure_ascii=False)) // 5


def test_slim_schema_survives_recursion_and_examples() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"examples": ["x" * 300], "description": "长" * 300}},
        "items": {"type": "string", "description": "长" * 300},
    }
    slim = slim_schema(schema)
    assert "examples" not in slim["properties"]["a"]
    assert len(slim["properties"]["a"]["description"]) <= 160


def test_slim_schema_reaches_defs() -> None:
    slim = slim_schema(_huge_schema())
    inner = slim["$defs"]["x"]["properties"]["a"]["description"]
    assert len(inner) <= 160
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/test_mcp_slim.py -q` → `ModuleNotFoundError: zenagent.mcp.slim`。

- [ ] **Step 3: 实现 `slim.py` 并在 `_make_tool` 接线**

递归遍历 dict：key 为 `description` → `slim_description(value, limit)`；key 为 `examples`/`example` → 丢弃；`enum`/`required`/`type`/`default`/`$ref`/`properties` 之外的键原样保留（未知键也保留，只是描述被截）；列表逐项递归并只接受 dict 元素；用 `seen` 集合防自引用环。

- [ ] **Step 4: 跑测试确认通过** — `uv run pytest tests/test_mcp_slim.py tests/test_mcp.py -q`（`tests/test_mcp.py` 若断言完整描述文本，改为断言 `slim_description` 后的前缀）。

- [ ] **Step 5: 实测收益并记录**（写进 CHANGELOG 的那句里）：

```bash
uv run zen -p "回答两个字：收到" -m zai-coding-cn/glm-5.3-flash --yes --json | python3 -c "import sys,json;print(json.load(sys.stdin)['usage']['input'])"
```

（改前本机 32,205；改后应 ≤ ~9,000。数值贴进 CHANGELOG。）

- [ ] **Step 6: Commit**

```bash
git add zenagent/mcp/slim.py zenagent/mcp/manager.py tests/test_mcp_slim.py tests/test_mcp.py
git commit -m "feat(mcp): slim tool descriptions and schema prose before they reach the prompt"
```

---

### Task 4: thinking 默认 medium

**Files:**
- Modify: `zenagent/app/runtime/assembly.py:456`、`zenagent/app/runtime/provider_reload.py:101`、`zenagent/cli/main.py`（`--thinking` 帮助文字）
- Test: `tests/test_cli.py`（133-134 行）

**Interfaces:**
- Produces: 推理模型默认 `thinking == "medium"`（`--thinking`/`[model] thinking` 显式值仍然优先）。

- [ ] **Step 1: 改测试**

```python
# tests/test_cli.py，原注释与断言
# a reasoning model defaults to thinking=medium (Pi parity; high is opt-in)
assert captured["thinking"] == "medium"
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/test_cli.py -q` → 期望 `'medium'`，实际 `'high'`。

- [ ] **Step 3: 改实现** — 两处 `"high" if model.reasoning else "off"` → `"medium" if model.reasoning else "off"`；`provider_reload.py:101` 的 `(runtime.agent.thinking or "high")` → `"medium"`；帮助文字 `(default: high for reasoning models, ...)` → `(default: medium for reasoning models, ...)`。

- [ ] **Step 4: 跑测试确认通过** — `uv run pytest tests/test_cli.py tests/test_loop.py -q`。

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/runtime/assembly.py zenagent/app/runtime/provider_reload.py zenagent/cli/main.py tests/test_cli.py
git commit -m "feat: default thinking level medium for reasoning models (high stays opt-in)"
```

---

### Task 5: 启动静默

**Files:**
- Modify: `zenagent/skills.py:212`（重复技能警告）、`zenagent/app/support.py:161`（裸 `default_model` 告警）、`zenagent/cli/main.py:299`（`await runtime.wait_mcp()`）
- Test: `tests/test_skills.py`、`tests/test_cli.py`

**Interfaces:**
- Produces: `discover_skills(...) -> tuple[list[Skill], list[str]]` 的 warning 列表里，重复项聚合成**至多一条**：`f"{n} duplicate skills differ across roots; run zen doctor to list them"`；能唯一解析的裸 `default_model` **不**追加 warning；headless 首轮等 MCP 的上限常量 `BOOT_MCP_WAIT_S = 2.0`（放 `zenagent/cli/main.py` 顶部，注释写明"连接仍在后台，下一轮自动接上"）。

- [ ] **Step 1: 写失败的测试**

```python
# tests/test_skills.py 追加：两个 root 下同名不同内容
def test_duplicate_skill_warnings_are_one_line(tmp_path) -> None:
    ...  # 造 3 个同名不同内容的 SKILL.md 于两个 root，调用 discover_skills
    assert len([w for w in warnings if "duplicate" in w]) == 1
```

```python
# tests/test_cli.py 追加：干净 headless 运行 stderr 为空（沿用现有 fake stream fixture）
def test_headless_clean_run_prints_no_warnings(fake_stream, tmp_path, monkeypatch) -> None:
    ...  # 跑 main(["-p", "hi", "--yes", "--json"])，monkeypatch 掉 mcp 为 None
    assert captured_stderr.getvalue() == ""


def test_headless_does_not_block_on_a_slow_mcp(fake_stream, tmp_path, monkeypatch) -> None:
    # 假的 mcp manager.start() 睡 5 秒：headless 首轮必须在 2 秒上限后开跑，
    # 且不因 MCP 缺失报错（连接在后台，下一轮 apply_mcp_tools 接上）。
    ...
    assert elapsed < 3.0
    assert "is_error" not in captured_stdout or json.loads(captured_stdout)["ok"] is True
```

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/test_skills.py::test_duplicate_skill_warnings_are_one_line tests/test_cli.py::test_headless_clean_run_prints_no_warnings -q`。

- [ ] **Step 3: 实现**

- `skills.py`：`kept is not None` 且内容不同时累加 `dupes += 1`，函数末尾只追加一条聚合 warning（保留首条具体路径在 `zen doctor` 里输出——若 doctor 直接调 `discover_skills`，把明细挪到一个 `discover_skill_duplicates()` 辅助函数给 doctor 用）。
- `support.py`：`find_unique_model` 命中时直接 `return model`，不 append；`zen doctor` 里对无 provider 的裸 id 单独提示。
- `cli/main.py`：`await runtime.wait_mcp(timeout=BOOT_MCP_WAIT_S)`。

- [ ] **Step 4: 跑测试确认通过** — `uv run pytest tests/test_skills.py tests/test_cli.py tests/test_mcp.py tests/test_doctor.py -q`（无 `test_doctor.py` 就改用 `tests/test_cli_doctor.py`，先 `ls tests | grep doctor`）。

- [ ] **Step 5: 手工验证**

```bash
cd /tmp && uv run --project /Users/mac/zen-agent zen -p "回答两个字：收到" -m zai-coding-cn/glm-5.3-flash --yes --json
# 期望：stderr 无输出，且不再出现 mcp compute-use 的 30 秒超时
```

- [ ] **Step 6: Commit**

```bash
git add zenagent/skills.py zenagent/app/support.py zenagent/cli/main.py tests/test_skills.py tests/test_cli.py
git commit -m "fix(cli): quiet startup — aggregate skill dupes, drop resolvable model nag, bound MCP boot wait"
```

---

### Task 6: 预算门禁（只许降）+ crisp eval

**Files:**
- Modify: `zenagent/prompts/spec.py`（两个新常量 + `__all__`）
- Modify: `tests/test_prompts_budget.py`
- Modify: `scripts/eval.py`（`expect.max_output_chars`，约 392 行 `output_contains` 旁）
- Create: `evals/cases/crisp_fizzbuzz.json`

**Interfaces:**
- Produces: `spec.HARNESS_PROMPT_TOKEN_BUDGET: int`、`spec.TOOL_SCHEMA_TOKEN_BUDGET: int`；`eval.py` 支持 `expect["max_output_chars"]`，超限时 `problems.append(f"output {len(text)} chars over budget {limit}")`。

- [ ] **Step 1: 写失败的测试**（追加到 `tests/test_prompts_budget.py`）

```python
def test_harness_prompt_tokens_stay_within_budget() -> None:
    import json
    from prompt_fixtures import golden_tools
    from zenagent.prompts.lean import lean_tools
    from zenagent.prompts.registry import read_block
    from zenagent.prompts.spec import (
        HARNESS_PROMPT_TOKEN_BUDGET, SYSTEM_BLOCK_ORDER, TOOL_SCHEMA_TOKEN_BUDGET,
    )
    from zenagent.providers.limits import estimate_text_tokens

    tools = lean_tools(golden_tools())
    text_tokens = sum(estimate_text_tokens(read_block(b)) for b in SYSTEM_BLOCK_ORDER)
    text_tokens += sum(estimate_text_tokens(t.description) for t in tools)
    schema_tokens = sum(estimate_text_tokens(json.dumps(t.parameters)) for t in tools)
    assert text_tokens <= HARNESS_PROMPT_TOKEN_BUDGET, text_tokens
    assert schema_tokens <= TOOL_SCHEMA_TOKEN_BUDGET, schema_tokens
```

- [ ] **Step 2: 跑测试确认失败** — `ImportError: cannot import name 'HARNESS_PROMPT_TOKEN_BUDGET'`。

- [ ] **Step 3: 实现** — 在 `spec.py` 加常量（`HARNESS_PROMPT_TOKEN_BUDGET = 900`、`TOOL_SCHEMA_TOKEN_BUDGET = 2850`，真实默认 25 工具 roster 实测 886 / 2,695，注释写实测值与"只许降"）；若实测超预算，先降 snippet 长度到 ≤100 字符或把 opt-in 工具移出默认 roster，**不许把常量调高**。`eval.py` 加 `max_output_chars` 分支。

```json
{
  "id": "crisp_fizzbuzz",
  "prompt": "在当前目录写一个 fizzbuzz.py，实现 fizzbuzz(n) 返回长度 n 的字符串列表；再写 test_fizzbuzz.py 用 pytest 覆盖 3/5/15；然后运行 pytest。",
  "options": {"max_turns": 8, "thinking": "medium"},
  "expect": {"max_turns": 6, "max_output_chars": 400, "termination": "stop"}
}
```

- [ ] **Step 4: 跑测试确认通过** — `uv run pytest tests/test_prompts_budget.py -q`；真模型用例按需跑 `./scripts/eval.sh --model zai-coding-cn/glm-5.3-flash --filter crisp_fizzbuzz`（花钱，不进主门禁）。

- [ ] **Step 5: Commit**

```bash
git add zenagent/prompts/spec.py tests/test_prompts_budget.py scripts/eval.py evals/cases/crisp_fizzbuzz.json
git commit -m "test(prompt): ratchet budgets for harness prompt text and tool schemas; add crisp eval case"
```

---

### Task 7: 文档与 CHANGELOG

**Files:**
- Modify: `CHANGELOG.md`（顶部未发布区加一条中文条目，含改前/改后 `usage.input` 实测值、`ZENAGENT_TOOL_DOCS=full` 逃生门、两个新预算常量、`PROMPT_VERSION 2026-12-25.1`）
- Modify: `docs/guide/config.md`（环境变量一节加 `ZENAGENT_TOOL_DOCS`）与 `AGENTS.md`（若其中"核心不变量"提到 thinking 默认或工具描述预算，同步）
- Test: 无（文档）

- [ ] **Step 1: grep 需要同步的句子** — `grep -rn "thinking.*high\|TOOL_TOTAL_BUDGET_CHARS\|tool_policy" AGENTS.md docs/guide docs/internals | head -20`，逐条核对。
- [ ] **Step 2: 写 CHANGELOG 条目**（实测数字，如 `32,205 → 8,7xx tokens`，含 `--no-mcp` 对照）。
- [ ] **Step 3: Commit**

```bash
git add CHANGELOG.md docs AGENTS.md
git commit -m "docs: lean-by-default — env knob, budgets, before/after prompt token measurements"
```

---

### 收尾（整分支）

- [ ] `bash scripts/check.sh`（ruff / mypy / check_shape / gen_rpc_ts / pytest 全绿）
- [ ] 复测同一 fizzbuzz 任务（`/tmp` 空目录，`zai-coding-cn/glm-5.3-flash`），把 8 条消息 / 9 次工具 / 424 字 三个数与改后对比，贴给用户看。
- [ ] 重新跑本计划里的三条实测（prompt token、stderr 行数、最终答复字数），确认 32,205 → 个位数千、stderr 12 → 0。
