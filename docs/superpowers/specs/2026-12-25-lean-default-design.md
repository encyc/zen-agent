# Lean-by-default 设计（短设计）

> 2026-12-25。起因：用户反馈 zen 比 pi 啰嗦。以下数字全部是同一台机器、同一模型
> （`zai-coding-cn/glm-5.3-flash`）、同一目录下的实测，不是读文档的结论。

## 为什么要改

| 量（同模型同目录） | zen 0.22.6 | pi 1.3.0 |
| --- | --- | --- |
| 用户开口前的 prompt | 32,205 tokens（仓库内 36,144） | 24,212（其中 skills 22.7k 是用户自己装的） |
| 关掉 MCP/skills 后 | 6,068 | 1,465 |
| 内置工具数 | 29 | 4 |
| 默认 thinking | high（`app/runtime/assembly.py:456`） | medium（`core/defaults.js:1`） |
| 每次启动 stderr | 12 行（9 条 skill 重复、1 条 default_model、1 条 MCP 超时 30s） | 空 |
| 本机历史会话中位数：最终答复 | 524 字 | 194 字 |

同一个 fizzbuzz 任务上两边是打平的（zen 8 条回复 / 9 次工具 / 424 字；pi 9 轮 / 9 次工具 /
485 字），所以**不是内核能力上限**，是三处默认值和一堆被无条件征税的设施。

分解（实测，`zen -p "回答两个字：收到"` 的 `usage.input`）：

- 32,205 → `--no-mcp` 7,244：**MCP 工具描述与 schema 占 24,961**（钉钉 ~40 个工具，每个带
  上千字中文 docstring，每轮全量进请求）。
- 7,244 → `--no-skills` 6,068：技能索引 1,176。
- 6,068 是裸 harness：29 个工具描述块（`blocks/tools/*.md` 共 13.7KB）+ system 块。
- 仓库内再 +4,000 左右来自本仓库 `AGENTS.md`(8.9KB) 与 memory 索引（用户内容，不动）。

## 目标 / 非目标

目标：默认状态下"harness 自己的开销"降到 pi 的量级；启动静默；有只许降的预算门禁。

非目标：不删功能（subagent / swarm / memory / MCP / 桌面 / bot 全部保留）；不动内核循环、
事件协议、会话文件格式；不让用户去改自己的 AGENTS.md / skills。

反目标：把 lean 做成一个没人会切的开关（那就等于没改）；或者为了省 token 把工具的
*行为契约*（先读再写、写前必须读过）从描述里删掉——省了字、换来错误调用。

## 考虑过的做法

- **A. lean 成为默认，全量工具文档按需开（选中）**：默认只给每个工具一句话（≤140 字符），
  `ZENAGENT_TOOL_DOCS=full` 拿回原块。理由：用户感受到的是默认体验，不是开关。
- **B. 新增 `zen --lean`，默认不动（否决）**：没人会切；且每次都要解释两种模式。
- **MCP 懒加载 / 工具搜索（否决，本期）**：要么让模型看不见工具（要新的发现机制），要么把
  40 个工具折成网关（改工具名契约、桌面与权限显示全跟着动）。先用"削描述 + 削 schema
  属性描述"拿到 ~90% 收益，工具名一个不变（名字是用户记忆与 skill 里引用的东西）。
- **靠用户关插件（否决作为唯一手段）**：把责任推给配置，等于承认默认值没态度。

## 决定（附精确值）

1. **工具描述一句话**：新增 `zenagent/prompts/lean.py`。`SNIPPETS: dict[str, str]` 覆盖全部
   `TOOL_BLOCK_NAMES`（29 项）及未建独立块的 6 个内置工具（`checkpoint`、`rewind`、
   `github`、`lsp`、`memory`、`memory_write`，共 35 项），每条 ≤140 字符、单行；未知名字
   （MCP/扩展工具）退到 `first_sentence(description, 140)`。**唯一的裁剪点**放在
   `zenagent/app/runtime/skills_recompose.py::recompose` 里 `active = runtime.tool_registry.active()`
   之后（`_custom_tools` 保持调用方原样，`_extension_tools` 走 `lean_tools`）。
   `ZENAGENT_TOOL_DOCS=full` 时原样。
   一句话里必须保留每个工具的操作性那一句（见 Review Focus），`blocks/tools/*.md` 原文不动。
2. **system 块**：`system.closing` → `Be concise in your responses.`；
   `system.tool_policy` 只留 Specialized（保留 `must use`）/ General 两行，删掉
   Exploration / Act / Decide / Ask / History / Delegation 六条强制流程；
   `system.tool_policy_todo` 整块退出 `SYSTEM_BLOCK_ORDER`（`todo` 工具照旧存在，不强制
   "3+ 步先写计划"）。`spec.py` 的 `budget_chars` 跟着下调（tool_policy 1320→190、closing
   100→40、todo 块移除），`PROMPT_VERSION` → `2026-12-25.1`，golden 重生。
3. **MCP 削 schema**（`ZENAGENT_TOOL_DOCS=full` 对 MCP 同样生效，`mcp/slim.py::docs_full`）：
   新增 `zenagent/mcp/slim.py`（叶子，无运行时导入）：
   `slim_description(text, limit=140)`（`manager._make_tool` 扣除 `[server] ` 前缀长度后传入）、
   `slim_schema(schema, limit=160)`（仅在 schema 关键字上下文中截断 `description`/`title`、
   删 `examples`/`example`；`properties`/`patternProperties`/`$defs`/`definitions`/`dependentSchemas`
   下的键名与 `default`/`const`/`enum` 字面值原样保留）。`McpManager._make_tool` 用它；不改工具名、
   不原地修改 `input_schema` 原件以便 `ZENAGENT_TOOL_DOCS=full` 还原（运行时校验读的是瘦身后的
   `AgentTool.parameters`）。
4. **thinking 默认 medium**：`app/runtime/assembly.py:456`、`app/runtime/provider_reload.py:101`、
   `app/models.py`、`app/swarm_wiring.py`、`subagent/policy.py`、`desktop/src/dev/bridgeChat.ts`，
   以及 `--thinking` 的帮助文字。
5. **启动静默**：skill 重复警告聚合成一行并指向 `zen doctor`（doctor 新增 `skills` 行完整列出两边路径）；
   能唯一解析的裸 `default_model` 不再告警（`zen doctor` 里照旧提示）；headless 的
   `await runtime.wait_mcp(timeout=BOOT_MCP_WAIT_S)` 加 2 秒上限，且 `apply_mcp_tools` 按
   `connected_names` 增量挂载——超时时已连上的健康 server 照常挂载，卡死的 server 在本次一次性
   运行中跳过并在退出时关闭（交互式前端才有下一轮）。
6. **门禁（只许降）**：门禁放在已有的 `tests/test_prompts_budget.py`（§6.3 预算的老家，
   repo 的 `check.sh` 已跑 pytest），不新增脚本：
   - harness 自有的 prompt 文本 token ≤ 900（真实默认 25 工具 roster 实测 886）；
   - 默认 roster 的工具 schema（`json.dumps(parameters)`）token ≤ 2,850（真实默认 25 工具实测
     2,695，pi 只有 4 个工具；见 2026-12-25 review 后的修订）；
   - 常量写在 `zenagent/prompts/spec.py` 的 `HARNESS_PROMPT_TOKEN_BUDGET` /
     `TOOL_SCHEMA_TOKEN_BUDGET`，注释同上行"只许降"。
   行为门禁（真模型、花钱、不进主门禁）：`scripts/eval.py` 支持 `expect.max_output_chars`，
   加 `evals/cases/crisp_fizzbuzz.json`（`max_turns: 6`、`max_output_chars: 400`）。

## 留给实现者

- `SNIPPETS` 29 条的具体措辞由实现者写，约束只有：≤140 字符、单行、保留操作性那一句、与
  工具实际行为一致（写完后跑一遍 `tests/test_prompts_tools.py`）。
- MCP schema 截断对 `enum` 很大（>20 项）的属性：保留 enum、只截描述；若 schema 顶层就有
  `description`，一并截。
- 预算数字在任务 1–3 落地后按实测填进常量，留 ≤10% 余量，不许调高。
