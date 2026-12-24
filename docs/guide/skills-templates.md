# Skills 与提示词模板

两者都是「文件即扩展」，但用途不同：

- **Skills**：给**模型**用。只把 `name + 一行 routing hint` 放进 system prompt，正文由模型按需用
  `read_skill` 加载——所以放 100+ 个 skill 也只占十几 KB。
- **Templates**：给**你**用。在 REPL 里敲 `/name args`，展开成一段 prompt 发出去。

## Skills

目录结构（四个根，按优先级从高到低）：

```
<repo>/.zenagent/skills/pdf-report/SKILL.md   # 项目级（zen 自己的布局，最优先）
<repo>/.agents/skills/pdf-report/SKILL.md     # 项目级 · 跨工具共享
~/.zenagent/skills/pdf-report/SKILL.md        # 用户级（zen 自己的布局）
~/.agents/skills/pdf-report/SKILL.md          # 用户级 · 跨工具共享
```

`.agents/skills` 是跨 harness 的事实约定（Codex、Cursor、Copilot、Gemini CLI 都读它），
所以和这些工具共用的技能库不用再软链进每个 harness 的目录。同一层里项目根压过用户根；
同名的重复项只在两份内容**不同**时才 warning，相同（复制或软链）视为正常，静默去重。

文件格式（frontmatter 手写解析，不依赖 YAML；支持 SKILL.md 实际会用的那部分 YAML）：

```markdown
---
name: pdf-report
description: Build a PDF status report from a CSV
---
1. Read the CSV with read_file.
2. Generate the report with bash.
```

行为：

- `name` 缺省用目录名；`description` 缺省用正文第一行。
- 支持折叠/字面块标量（`description: >-` / `|`）和嵌套元数据（`compatibility:`、
  `triggers:` 等列表/映射会被跳过而不是判为格式错误），所以带这类元数据的第三方
  SKILL.md 也能被读到。
- frontmatter 未闭合 / 顶层行缺冒号 → 跳过该 skill 并 warning，不影响其他。
- 进 prompt 的不是原始 description，而是一行 **routing hint**：首句 + 触发子句
  （`Use when…` / `当…时`），按子句边界截断到 `[limits.skills].description_chars`
  （默认 90 字符）。200 个技能的原始描述会长到 30–40KB，hint 让它落在 15KB 量级，
  而"什么时候该用"这个关键信息还在。
- 索引上限 `[limits.skills].max_index_bytes`（默认 12KB）。超预算时先**缩 hint**
  （90 → 70 → 55 → 40），再**去掉 hint 只列名字**（每个技能一行 `- 名字`，`read_skill`
  读正文）——模型第一个要回答的问题是"有哪些技能"，不是"每个技能细节"。
  只有连名字都放不下才显示 "more skills omitted"；200 个技能的库现在是
  ~3.6KB 的名字表而不是截断后的 11KB hint 列表。
- hint 有**两档来源**，取"现在能拿到的最好那个"：
  1. **确定性预览**（默认，永远可用、零延迟）：首句 + 触发子句，纯函数，无网络。
  2. **模型压缩**（后台填充，命中即用）：同一份提示词走一次小请求，压成
     ≤12 个词的 routing hint，结果按 description 内容哈希存进
     `~/.zenagent/skill-hints.json`。**从不阻塞会话启动**——本次用预览，
     下次启动（或 `/reload`）拿到压缩结果就换掉；provider 不可用时预览一直用下去。
     描述一改，哈希变，旧 hint 自动失效。注入 stream_fn 的调用方（测试/SDK）
     不会触发这些后台请求。
- `read_skill` 的工具描述只说技能数量，不再重复列出全部名字（名字已经在索引里，
  115 个技能会让描述白涨 2KB）。
- `read_skill` 返回正文，上限 32KB，超出截断并标注。
- `read_skill` 是只读工具，不需要 `--yes`。
- `/skills` **先重扫 skills 根目录再列出**（纯文件读取，15 个 skill 约 0.7ms），
  所以列表永远是磁盘真相，不会显示启动时的旧快照：
  - **TUI/app**：发现变化就同时换掉 `read_skill` 的工具清单和 prompt 索引，立刻可用；
  - **REPL**：只重扫展示（REPL 的发现是一次性打包 skills/templates/extensions 的，
    在展示命令里就地重建等于重跑扩展），列表尾部会提示
    `changed on disk (...): /reload applies them`；`--no-skills` 启动时只提示已禁用；
  - agent 正在运行时两处都只报告变化、不动工具（见下文「热加载」）。

### 用户侧调用：`/skill:<name>`

除了模型自己 `read_skill`，你也可以直接调用一个 skill（omp 风格）：

```
/skill:pdf-report review report.csv
please /skill:pdf-report review this file
```

- REPL 和 TUI 的 `/` 补全/提示里会出现 `skill:<name>`（带 description 与类型标签）；
  **行首和句子中间**都支持，句子中间的 token 前后的散文会作为参数传进 skill。
- 提交时前端会**重新读取 SKILL.md 正文**并注入成一条 user 消息：
  `[skill:<name>]` 标记行 + `[IMPORTANT: User invoked …]` + 正文（32KB 截断）+
  skill 目录提示（相对路径按目录解析）+ `User: <args>`。模型不需要自己决定去读哪个 skill。
- TUI 转录里显示为一行 `✦ skill:<name> · args`，`enter`/`space`/点击可展开查看注入正文；
  session 文件里仍是完整正文，导出/回放语义不变。
- 未知 skill 会报错并列出可用名字；`--no-skills` 时菜单里不出现、提交也不会拦截。
- 类型标签：内置命令 `command ·`、模板 `template ·`、扩展命令 `extension ·`、
  skill `skill ·`（TUI 目前只支持内置命令与 skill）。

## Templates

```
.zenagent/commands/review.md
~/.zenagent/commands/review.md
```

```markdown
---
description: Review a file carefully
---
Review {{args}} and list concrete problems.
```

- <span v-pre>`{{args}}`</span> 替换成参数；<span v-pre>`{{args:staging}}`</span> 无参数时用默认值。
- 没有占位符时，参数作为新段落追加。
- 模板名来自文件名（可被 frontmatter 的 `name` 覆盖）。
- 项目级覆盖用户级。
- `/help` 列出模板；补全会把模板名并进斜杠命令。

## 热加载：`/skills` 与 `/reload`

会话中途新增/修改 skill、模板、扩展后，不用重启，两个命令分两档：

| 命令 | 重扫什么 | 代价 | 运行中（agent 正在跑） |
|---|---|---|---|
| `/skills` | 只重扫 skills 根目录 | 纯读取，0.7ms/15 个 | 只提示「跑完生效」，**不改** `agent.tools` |
| `/reload` | skills + templates + extensions（TUI 还会重连 MCP） | 会**重新执行**扩展代码 | 直接拒绝 |
| `/mcp` | 重连 MCP server 并重建工具表 | 网络往返，可能数秒 | 跳过刷新、只列状态（并注明本次未刷新） |

TUI/app 的 `/skills` 会把变化直接采纳（重建 `read_skill` + 索引）；
REPL 的 `/skills` 只重扫展示并在有变化时提示 `/reload`——REPL 的发现是
skills/templates/extensions 一次打包的，就地采纳等于在展示命令里重跑扩展。

`/reload` 之后：

- 重新发现 skills/templates/extensions；
- 更新 `agent.tools` 与 system prompt；
- 刷新模板表（REPL 还会刷新扩展命令表；TUI 目前只执行内置命令，扩展命令尚未接线）；
- 旧的扩展 hooks 先退订再重订，不会重复投递事件。

`/skills` **故意**不做完整 reload：`load_extensions()` 内部是 `exec_module()` + `register(api)`，
把一个会执行用户代码的动作挂到纯展示命令上，等于每敲一次 `/skills` 就重跑一遍扩展。
所以它只重扫 skills（纯读），并把 skills 那部分工具/索引换掉——避免「列表显示 16 个、
`read_skill` 只认识 15 个」这种不一致。

`--no-skills` 启动时 `/skills` 只提示已禁用，不扫盘。

注意：补全列表（prompt_toolkit completer）在 REPL 启动时构建，`/reload` 不会重建它——
输入 `/` 补全可能看不到新模板，但直接敲命令是可用的。

## 源码对照

- Skills：`zenagent/skills.py`（`discover_skills`、`build_skill_tool`、`skills_prompt_index`、`default_skill_roots`）
- frontmatter：`zenagent/frontmatter.py::parse_frontmatter`
- Templates：`zenagent/templates.py`（`discover_templates`、`expand`、`default_template_roots`）
- REPL 展开与 `/reload`：`zenagent/cli/repl.py`（`discover_runtime`、`reload_runtime`）
- TUI/app 层：`zenagent/app/runtime/core.py`（`_recompose`、`refresh_skills`、`rediscover`）、
  `zenagent/app/commands/registry.py`（`_skills`、`_reload`）
- 对应测试：`tests/test_skills.py`、`tests/test_templates.py`、`tests/test_repl_logic.py`、
  `tests/test_app_discovery.py`
