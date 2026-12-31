# Changelog

All notable changes to ZenAgent (`zenagent-py`). The version in this file
matches the release tag; older history is in the repository tags and commits.

## v0.22.8 — 2026-12-31

**上下文管理收口：将分散在 `config.py` 与多处运行时代码中的预算状态、溢出裁剪与请求前投影统一收拢到薄管道模块 `zenagent/context_pipeline.py`（`ContextPipeline`），统一 CJK 感知 token 估算口径，并修复缩容阶段被陈旧 `last_usage` 误裁剪的边界问题。**

### Changed

- **新增薄上下文管道 `ContextPipeline`**（`zenagent/context_pipeline.py`、`zenagent/config.py`、`tests/test_context_pipeline.py`）：迁出 `PRUNE_TRIGGER` / `PRUNE_TARGET` / `token_estimate` / `naive_overflow_prune` / `ContextGuard`（作为 `ContextPipeline` 兼容别名，`zenagent/config.py` 保留同一对象 re-export）；统一预算状态 API（`on_event`、`set_model`、`reset_usage`、`sync_transcript`、`effective_usage_api`、`occupancy`）与有序同步/异步预裁剪 `stages`；`token_estimate` 与 `naive_overflow_prune` 统一切换到 `estimate_prompt_tokens`（含 CJK 宽字符修正）。
- **主运行时与 Subagent 统一接入 `ContextPipeline`**（`zenagent/app/runtime/{assembly,core,types,provider_reload}.py`、`zenagent/app/{compaction_chat,models,support}.py`、`zenagent/subagent/runtime.py`、`docs/reference/file-map.md`、`tests/test_app_runtime.py`）：在 `assembly.py` 提供 `make_rewind_stage` 挂载到主 `Runtime.guard`，`Runtime._transform_context` 精简为委托调用，消除 4 处散落的 `last_usage` 手动同步并保持模块图 0 循环依赖；Subagent 复用同一 `ContextPipeline`。

### Fixed

- **缩容型 stage 后重估上下文占用**（`zenagent/context_pipeline.py`、`tests/test_context_pipeline.py`）：当预裁剪 stage 减少消息数或缩小估算 token 时，本次 `naive_overflow_prune` 忽略陈旧 `last_usage` 并按当前缩容结果重算，避免误删轮次；`sync_transcript` 在切换至空会话或无 assistant 消息时同步清空 `last_usage` 与 `last_usage_api`。

## v0.22.7 — 2026-12-26

**默认瘦身（lean by default）：同一模型同一目录实测——用户开口前的 prompt 32,205 → 21,370 tokens（关掉 MCP 后 6,068 → 4,129），启动 stderr 12 行 → 2 行，headless 冷启动 ~30s → 4s，推理模型默认 thinking high → medium。不是删功能：subagent / swarm / memory / MCP / 桌面 / bot 全部保留，全部工具文档仍可用 `ZENAGENT_TOOL_DOCS=full` 打开。**

### Added

- **一句话工具描述成为默认**（`zenagent/prompts/lean.py`、`zenagent/app/runtime/skills_recompose.py`、`tests/test_prompts_lean.py`）：默认每个内置工具只给一行 ≤140 字符的描述（`SNIPPETS`，35 条，覆盖 `TOOL_BLOCK_NAMES` 的 29 项以及 `checkpoint` / `rewind` / `github` / `lsp` / `memory` / `memory_write`，逐条保住操作性那一句：先读后写、`tier` 三档、help-first）；未知工具（MCP/扩展）退到首句 + 硬截。裁剪点只有 `recompose` 一处（`runtime.tool_registry.active()` 之后；显式传入的 `_custom_tools` 保持原样，`_extension_tools` 走 `lean_tools`），所以恢复旧会话、切模型、MCP 后到工具都走同一条路。`ZENAGENT_TOOL_DOCS=full` 原样返回 `blocks/tools/*.md`（MCP 工具描述与 schema 也同时还原原文，`mcp/slim.py::docs_full`）；`blocks/tools/*.md` 原文不动。
- **MCP 描述与 schema 瘦身**（`zenagent/mcp/slim.py`、`zenagent/mcp/manager.py`、`tests/test_mcp_slim.py`、`tests/test_mcp_manager.py`）：`slim_description`（扣除 `[server] ` 前缀后仍 ≤140 字符，避免二次截断）与 `slim_schema`（仅在 schema 关键字上下文中将 `description`/`title` 截到首句 + 160 字符、丢 `examples`/`example`；`properties`/`patternProperties`/`$defs`/`definitions`/`dependentSchemas` 下的属性名与 `default`/`const`/`enum` 字面值原样保留，递归且防环，返回新对象不碰 `input_schema` 原件以便 `ZENAGENT_TOOL_DOCS=full` 还原——运行时 `validate_arguments` 校验的是瘦身后的 `AgentTool.parameters`）。钉钉 43 个工具原先在每轮里占 24,961 tokens（32,205 的 77%），瘦身后 16,077；剩下的 16k 是 schema 结构本身（单个 `insert_document_block` 3,630 tokens、267 个字符串叶子）。后续方向：每 server 一个网关工具。
- **预算只许降**（`zenagent/prompts/spec.py`、`tests/test_prompts_budget.py`）：`HARNESS_PROMPT_TOKEN_BUDGET = 900`（真实默认 25 工具 roster 实测 886：system 块 + 25 个工具描述）、`TOOL_SCHEMA_TOKEN_BUDGET = 2850`（同 25 工具实测 2,695；pi 是 4 个工具 1,465 的整份裸 prompt）。超预算只能降描述或把 opt-in 工具请出默认 roster，不许调高常量。
- **eval 的答案长度断言与 crisp 用例**（`scripts/eval.py`、`evals/cases/crisp_fizzbuzz.json`、`tests/test_evals_runner.py`）：`expect.max_output_chars` 进入 `check_result`；新用例 fizzbuzz（`max_turns: 6`、`max_output_chars: 400`、`termination: stop`）。`scripts/eval.py` 默认改走 `compose_system` 真实系统提示与 `lean_tools`（不再被硬编码 `system_override` 绕过），并在 `on_event` 中实际强制执行 `options.max_turns` / `options.max_cost`（此前移除了陈旧的 `Agent(max_turns=…, max_cost=…)` 关键字后静默失效）。

### Changed

- **页面 prompt 去掉强制流程仪式**（`zenagent/prompts/blocks/system/{closing,tool_policy,tool_policy_todo}.md`、`zenagent/prompts/spec.py`、`zenagent/prompts/__init__.py`、`tests/golden/prompts/`、`tests/test_todo.py`、`tests/test_prompts_compose.py`、`tests/test_prompts_budget.py`）：`closing` 由「Answer concisely. Explain what you did when you finish.」改为 pi 那句 `Be concise in your responses.`；`tool_policy` 从 8 条砍到 2 条（Specialized / General，保留 `must use`），删掉 Exploration / Act / Decide / Ask / History / Delegation 六条强制规则与 `tool_policy_todo` 整块（`todo` 工具照旧存在，不再被要求"3+ 步先写计划"）；`PROMPT_VERSION 2026-12-24.2 → 2026-12-25.1`；预算 `tool_policy` 1320→190、`closing` 100→40、`test_todo` 词数上限 320→100；golden 重生。实测本机历史会话中位数：最终答复 524 字（pi 194 字）。
- **推理模型默认 thinking high → medium**（`zenagent/app/runtime/assembly.py`、`provider_reload.py`、`zenagent/app/models.py`、`zenagent/app/swarm_wiring.py`、`zenagent/subagent/policy.py`、`zenagent/cli/flags.py`、`desktop/src/dev/bridgeChat.ts`、`tests/test_cli.py`、`tests/test_no_default_model.py`、`tests/test_tui_usability.py`、`tests/test_subagent_router.py`）：启动、切模型、`ModelManager`、swarm worker、subagent 策略（`model_override` / `profile.model_override` / `tier`）与桌面 dev mock 统一 `medium`，`high` 仍是 opt-in（`--thinking high` / `/thinking` / 档位选择器）。pi 的默认就是 `medium`（`core/defaults.js`）。
- **启动静默**（`zenagent/skills.py`、`zenagent/app/support.py`、`zenagent/app/runtime/core.py`、`zenagent/cli/main.py`、`zenagent/cli/doctor.py`、`tests/test_skills.py`、`tests/test_app_support.py`、`tests/test_cli.py`、`tests/test_mcp_boot.py`、`tests/test_doctor.py`、`tests/test_app_runtime.py`）：两个 root 下分叉的重复技能从每 skill 一行聚合成一行（`N duplicate skills differ between skill roots; run zen doctor to list them`），`zen doctor` 新增 `skills` 行完整列出被遮蔽/生效两边路径（不再截断）；能唯一解析的裸 `default_model` 不再每次启动告警（`zen doctor` 的 config 行显示 `→ provider/id` 固定形式）；headless 的 `wait_mcp()` 加 2 秒上限（`BOOT_MCP_WAIT_S`），并在 `apply_mcp_tools` 中按 `connected_names` 增量挂载——超时时已连上的健康 server 照常可用，卡住的 server 在本次一次性运行中跳过并在退出时关闭（不挂死 30 秒）。

## v0.22.6 — 2026-12-25

**五面能力对齐 Round 2（Wave 1–3）：补齐 MCP 项目级开关、跨会话 Usage Ledger、`zen` 会话内 `/ssh`、TUI `/settings` Router 开关，并将 `/skill:<name>`、共享命令、`templates` 与 `extension_commands` 收口到单一解析入口。**

### Added

- **MCP 项目级开关与作用域对齐**（`zenagent/app/commands/mcp.py`、`zenagent/cli/mcpcmd.py`、`zenagent/app/commands/registry.py`、`zenagent/app/commands/slash_args.py`）：共享 `/mcp` 与 CLI `zen mcp` 对齐 `list` / `enable` / `disable` / `scope <name> global|project` / `trust <name>` / `retry`；修改配置后调用 `reconfigure_plugins()` 重载运行中 MCP，启用未信任项目 server 时明确提示仍需 `trust`，`zen mcp trust` 校验项目层存在性。
- **会话内 `/ssh` 只读与连通性测试命令**（`zenagent/app/commands/ssh.py`、`zenagent/app/commands/registry.py`、`zenagent/app/commands/slash_args.py`）：新增共享 `/ssh [list | show <alias> | test <alias>]`（共享命令增至 63 条），支持 `ssh_config` 别名与 `port=None` 安全展示，严禁回显私钥内容。
- **TUI `/settings` 补齐 Provider Router 开关**（`zenagent/cli/tui/screens/editors.py`、`zenagent/i18n/{en,zh}.py`）：模型页新增 `router` 开关行并实时持久化重载。
- **统一斜杠/技能/模板/扩展命令解析入口**（`zenagent/app/commands/dispatch.py`、`zenagent/cli/tui/app_parts/drafts.py`、`zenagent/cli/repl.py`、`zenagent/cli/rpc/ops_config.py`、`zenagent/cli/rpc/server.py`、`zenagent/cli/rpc/protocol/_views.py`、`zenagent/cli/acp/commands.py`）：抽取 `resolve_slash_input()` 统一句中与行首 `/skill:<name>`、共享命令、`templates` 与 `extension_commands`，接入 TUI、REPL（保留 `handle_repl_local_slash` 对 `/followup`/`/queue` 等本地命令支持）、RPC（`commands[].source`、`command` 支持模板提交与扩展命令、`prompt` 展开 skill/template）与 ACP。

### Changed

- **Usage 统计统一到 `JsonlUsageLedger.summarize_window`**（`zenagent/usage_ledger.py`、`zenagent/usage.py`、`zenagent/cli/usagecmd.py`、`zenagent/cli/tui/screens/pickers.py`、`zenagent/app/commands/registry.py`）：新增带窗口过滤与费用统计的 `summarize_window(days=..., since_ms=...)`（保持 Desktop `summarize()` 契约不变），统一驱动 `zen usage`（支持 `--days N` 与 `--since Nd`）、共享 `/usage [days]` 与 TUI `open_usage_dashboard`。
- **文档基线同步**（`docs/frontend-matrix.md`、`README.md`、`README.zh-CN.md`、`docs/guide/commands.md`、`docs/guide/rpc-sdk.md`、`docs/reference/file-map.md`）：刷新五端能力矩阵至 `v0.22.6` 真实状态并明确四项刻意保留的跨面边界。

### Fixed

- **ACP `/swarm` 与 Headless/ACP 非空闲唤醒边界**（`zenagent/cli/acp/commands.py`、`zenagent/app/chat.py`、`zenagent/app/runtime/bootstrap.py`、`zenagent/cli/acp/main.py`）：ACP 显式过滤 `/swarm` 并通过 `background_wakeup=False` 跳过空闲态无主唤醒订阅，保留活跃回合尾部结果消化。
- **TUI 前导空白斜杠指令与扩展命令错误前缀**（`zenagent/cli/tui/app_parts/drafts.py`、`zenagent/cli/acp/commands.py`、`zenagent/cli/repl.py`）：修复 `" /unknown"` 绕过未知命令提示及扩展命令报错缺少 `/{name}:` 前缀的问题。

## v0.22.5 — 2026-12-25

**桌面视觉语言升级（Lumen II）：光有了位置、温度与材质，Onest 字体随包；运行中的一切只以光表达——发光点、漂移的生命体征点阵、输入框边缘的滑行高光——且整个壳里不再有任何旋转的东西，由新的循环动效预算守卫。**

### Added

- **Lumen II token 层：光站有位置、烧有温度、材质是画出来的**（`desktop/src/styles/tokens.css`、`themes.css`、`base.css`、`desktop/src/ui/*.module.css`、`desktop/tests/lumen.test.ts`、`desktop/tests/tokens.test.ts`、`desktop/e2e/work-panel.spec.ts`）：新增光的位置 `--ds-light-x/y`（白天太阳在右上、夜里月亮低垂左下），壳里每个方向性渐变（bloom、sheen、cast shadow）都从那里出发；温度三件套 `--ds-light` / `--ds-light-core` / `--ds-light-tail` 全部由气候色派生，命名色板（VS Code、GitHub、Tokyo Night、Linear）带来自己的光即自动带来自己的温度；材质一律画出来、绝不模糊出来——受光面的光泽 `--ds-sheen/-top/-foot`、凸件的金属棱 `--ds-rim-metal`（上缘 specular 线、下缘 part-shade 线）、凹下去的地方 `--ds-surface-well` + `--ds-well-shade`；夜晚深色渐变叠加 `--ds-grain`（SVG feTurbulence 抖动，实测把最长的等色带从 ~213px 压到 ~6px）；五个浮动深度（soft/raised/canvas/knob，thumb 除外）的阴影都以受光边 `--ds-rim-lit` 收尾，日间 cast shadow 带负 x 偏移（光从右上来，影子往左下落）；窗格自带光 `--ds-pane-light`（昼 bloom、夜 sheen + bloom + grain）；「开着」是一种颜色的光 `--ds-emissive-core/-emissive/-halo`；抛光边缘的高光对 `--ds-glint` / `--ds-glint-glow`（白日纸面上是全强度的光、夜里是近白的月核）；boot 启动画布色表与各色板 `--dsw-alias-bg-base` 对齐（`desktop/index.html`）。`desktop/tests/lumen.test.ts` 新增 10 个单测守住：字体随包、色表一致、光的位置与温度、受光边、材质是画的、点阵抖动、英文文案空格、夜晚字体平滑。
- **Onest 随包发布**（`desktop/src/styles/fonts.css`、`desktop/src/assets/fonts/onest-latin-{400,500,600,700}-normal.woff2`、`desktop/public/licenses/Onest-OFL.txt`、`desktop/index.html`、`desktop/src/main.tsx`）：拉丁字体从「借系统的」（macOS 上是 Avenir Next，各平台不一）改为四权重（400/500/600/700）Latin 子集 woff2 随包自带，`font-display: swap`，400/500/600 预载，SIL Open Font License 1.1 文本随 `dist/licenses/` 发布；字体栈 `'Onest', -apple-system, BlinkMacSystemFont, 'Segoe UI Variable Text', …`，CJK 仍走平台字体；夜晚给正文开 `-webkit-font-smoothing: auto`（subpixel——`antialiased` 的细笔画在墨色底上读起来轻一档）。
- **运行中的表达：一个表面至多一个活物**（`desktop/src/ui/primitives.tsx`、`primitives.module.css`、`SidebarCoding.tsx`、`panes/PaneView.tsx`、`panes/panes.module.css`、`chat/RetryRow.tsx`、`chat/RetryRow.module.css`、`desktop/e2e/home.spec.ts`）：共享发光点 `StateDot` 支持 `data-live`——背景换成 emissive 光核渐变、外圈 `--ds-halo` 光晕、呼吸只动 opacity（`dot-pulse`）；侧栏会话行的绿珠、窗格页签的脉冲点、重试行里旋转的刷新图标全部退场，三处统一为一个呼吸的光点；旋转的 app 标记（`RunningMark`）删除，换成呼吸的光。
- **生命体征点阵与阶段词汇**（`desktop/src/ui/VitalsMark.tsx`、`VitalsMark.module.css`、`agentPhase.ts`、`chat/TurnProcess.tsx`、`desktop/tests/agentPhase.test.ts`、`desktop/e2e/home.spec.ts`、`desktop/src/i18n/messages.ts`）：过程行头部新增 `VitalsMark`——静止的 3×3 点阵，emissive 光以慢速钟摆在其中漂移（单层 transform，合成器一位），`prefers-reduced-motion` 时光停在中心成为静亮的场；新模块 `agentPhase.ts` 从当前运行的工具名推导阶段（`write/edit` 族 → editing，`bash/shell/subagent` 族与 MCP 工具 → executing，`read/glob/grep/web_search/fetch` 族 → gathering，间隙 → thinking），过程行文案从一句「运行中」变为「查阅中 · 2 个步骤」这类真话（zh `'{phase}中 · {steps} {unit}'`，en `'{phase} · {steps} {unit}'`，阶段词 4 键）。
- **Composer 边缘光**（`desktop/src/ui/composer/ComposerPlate.tsx`、`ComposerPlate.module.css`、`desktop/e2e/home.spec.ts`）：运行中（主键为停止或转向）输入框板块带 `data-running`，顶沿一道 glint 滑行——`--ds-glint` 白日是全强度的金光、夜里是近白的月核，辉光经 `--ds-glint-glow` 落在板面；两端用 mask 渐入渐出，不跳变；实现是单层 transform（`edgeLight`，合成器移动、无重绘），运行间隙停在原地淡出而非跳回；`prefers-reduced-motion` 时光停在缝中央、只以受光的缝表示运行中。Bot 面板复用同一板块组件自动继承。
- **循环动效预算**（`scripts/check-style-motion.mjs`、`desktop/tests/styleMotion.test.ts`）：样式守卫新增第三预算——凡 `infinite` 循环的 keyframes 只许动 `opacity` / `transform` / `background-position`（微光是穿过文字的渐变），且其中的 transform 不许旋转（`rotate`/`skew`/`matrix` 报「a loop turns」）；一次性动画（入场、按压力环）不受限。守护「整个壳里没有旋转的东西」这条规则在回归之前被抓住。
- **截图 review 工具**（`desktop/scripts/screenshots.mjs`）：`--review` 模式新增运行中、开场、悬浮层（模型菜单、命令面板、通知）四组场景与 2× 特写；`--only` 支持逗号分隔多场景，`ZEN_SHOTS_LOCALE` 选语言；fixture（会话状态、todos、git 数据）导出供探针脚本复用，且仅在直接调用时才开浏览器拍图（`invokedDirectly` 守卫），import 只取数据。

### Changed

- **README 设计语言章节重写并重拍全部截图**（`desktop/README.md`、`assets/screenshots/desktop-*.png`）：设计语言一节按落地的东西重写——光的位置与温度、画出来的材质、每个浮动深度的受光边、「一个表面一个活物」、以及循环预算保证它们永不旋转；四张 README 截图以新光照重拍。
- **i18n 目录修剪回预算**（`desktop/src/i18n/messages.ts`）：阶段词复用已有的 `status.thinking`（「思考」/「Thinking」），并删除三个自分支之前就无引用的死键（`composer.continuingHint`、`topbar.inspector`、`status.idle`），目录回到 844 条的形状预算。

## v0.22.4 — 2026-12-24

**MCP 按项目的开关与作用域移动、技能索引超预算时只列名字、思考回传对齐 pi-ai；项目记忆的后台整合、使用统计与重要性排序，并修掉测试写脏真实记忆库。**

### Added

- **MCP 项目级开关与作用域移动**（`zenagent/mcp/config.py`、`zenagent/app/runtime/plugin_wiring.py`、`zenagent/cli/rpc/ops_skills.py`、`zenagent/cli/rpc/protocol/_chat.py`、`_views.py`、`desktop/src/rpc/wire.gen.ts`、`desktop/src/ui/pages/McpSettings.tsx`、`desktop/src/state/catalogSlice.ts`、`desktop/src/state/appTypes.ts`、`desktop/src/i18n/messages-settings.ts`、`desktop/src/dev/bridgeSettings.ts`、`docs/guide/mcp.md`、`tests/test_mcp_project_scope.py`、`tests/test_mcp_rpc.py`）：每个项目新增一份本机停用名单 `~/.zenagent/projects/<project-key>/mcp_state.json`（`{"disabled": [...]}`，缺文件/坏文件按空集＝全开，不进 git），全局层定义的 server 也能只在本项目关掉而不影响别的项目；`plugin_wiring._load_runtime_mcp` 装配时过滤（显式 `--mcp-file` 不吃这份名单）。另新增 `move_mcp_server(name, target_layer)`：把有效定义（项目层同名优先）在 `~/.zenagent/mcp.json` 与 `<root>/.zenagent/mcp.json` 之间搬，落入项目层自动记 `trust_project_server`（等同用户自己执行 `zen mcp trust`）。RPC：`McpServerRow` 带 `enabled`；新增 `mcp.toggle`（`{name, enabled}`）与 `mcp.scope`（`{name, layer}`，未知 name 报错）；`add` / `remove` / `toggle` / `scope` 返回 `apply_pending` 并经 `_apply_or_defer()` 即时重装配运行中的会话（此前 add/remove 要重启才生效）；`add layer=project` 也自动记 trust；`ops_skills._mcp` 的 if-chain 拆成 `_mcp_add/_mcp_remove/_mcp_test/_mcp_toggle/_mcp_scope`。Desktop MCP 设置页每行新增 `role="switch"` 的「启用/停用」开关与「移入本项目 / 设为全局」按钮：停用行状态显示「已停用」仍可测试/移除；带 `env`/`headers` 的定义移入项目层前须二次确认（提示项目文件可被提交）；`catalogSlice` 新增 `setMcpEnabled` / `moveMcpServer`，`bridgeSettings` 开发桥补 `enabled` 与两个 op，`desktop/e2e/settings.spec.ts` 新增开关/作用域用例；设计文档 `docs/superpowers/specs/2026-12-24-mcp-project-scope-design.md` 与实施计划 `docs/superpowers/plans/2026-12-24-mcp-project-scope.md`。
- **思考回传（thinking replay）对齐 pi-ai**（`zenagent/providers/openai_completions.py`、`openai_responses.py`、`google_generative_ai.py`、`compat.py`、`zenagent/catalog.yaml`、`docs/internals/providers.md`、`tests/test_openai_stream.py`、`test_openai_responses.py`、`test_google.py`）：每个 `ThinkingContent.signature` 现在自带回放方式，不再靠按模型开关。`openai-completions`：thinking 块按流进来时的 wire 字段（`reasoning_content` / `reasoning` / `reasoning_text`，opencode-go 的 `reasoning` 归一化为 `reasoning_content`）回传，兼容 OpenRouter 的 `reasoning_details`（流式 delta 按 index 合并后 JSON 数组存 `signature`，回传写 `assistant.reasoning_details`）与 Copilot 的 `reasoning_opaque`（JSON 对象 `{field?, reasoning_opaque}`，回传写 `assistant.reasoning_opaque`）；`requires_reasoning_content_on_assistant` 收缩为无签名旧块（旧会话/fixture）的 `reasoning_content` 兜底；`catalog.yaml` 给 `opencode-go/deepseek-v4-pro` 与 `deepseek-v4.1-flash` 补 `compat: {requires_reasoning_content_on_assistant: true}`（2026-12-24 实测：网关在 tool-call assistant 轮接受并计入 `reasoning_content`，纯文本轮忽略）。`openai-responses`：`model.reasoning` 且有 reasoning effort（或 `provider == "xai"`）时请求带 `include: ["reasoning.encrypted_content"]`；`reasoning` output item 解析为 thinking 块，整条 item 的 JSON 存 `signature`，`response.completed.output` 补 `encrypted_content`（Azure 只在终局给）；回放把原 item 放回 `input`。`google-generative-ai`：`thought: true` part 解析为 thinking 块并保留最后一个 `thoughtSignature`；回放只对同 provider+同 model 历史生效（`{"thought": true, "text": …, "thoughtSignature": …}`，签名须合法 base64 且长度 %4==0），跨模型降级为不带签名的纯文本。另：`openai-completions` 的 thinking 回传改为默认按 `signature` 走（之前的 `requires_reasoning_content_on_assistant` 门控移除）。
- **Prompt 护栏（P1–P6 / P3）**（`zenagent/prompts/blocks/system/tool_policy.md`、`tool_policy_todo.md`、`read_skill.md`、`zenagent/prompts/spec.py`、`CHANGELOG.md`、`tests/test_todo.py`、`tests/golden/prompts/`）：`tool_policy` 新增/改写四条规则——`Exploration`（只读到能决定改动为止，然后动手或报告）、`Act`（信息够了就动手，不重开证据未变的决定）、`Decide`（多步改动前把选择/否决与理由记进笔记或计划并按记录走，不重新推导；不写 `todo` 字样以免未注册 todo 工具时出现它）、`Ask`（需求真有分叉时 `ask` 一次并给推荐；推翻已做决定要说出新证据）；`tool_policy_todo` 改为「3+ 步任务在首次工具调用前就调 todo，并在那里记录选择与否决」；`read_skill` 描述改为「系统提示会列出它们——库大时只列名字」。`PROMPT_VERSION` `2026-12-23.1 → 2026-12-24.2`；`system.tool_policy` 预算 860→1320、`system.tool_policy_todo` 220→260；`tests/test_todo.py` 的提示词词数上限 224→320；golden 全部重生。
- **后台记忆整合（memory consolidation）**（`zenagent/app/sessions/memory_consolidate.py`、`zenagent/prompts/blocks/memory_consolidate.md`、`memory_consolidate_user.md`、`zenagent/prompts/spec.py`、`zenagent/prompts/__init__.py`、`zenagent/app/runtime/assembly.py`、`zenagent/app/runtime/core.py`、`tests/test_memory_consolidate.py`）：一次 run 结束后用一个小的 provider 调用读本轮 transcript + 当前索引，产出候选记忆条目 JSON，由宿主校验后写入（模型不直接碰 store）。只对「真干活」的 run 触发（≥3 个 assistant tool-call 轮，或用户发了 `/remember`）；异步任务不阻塞会话、`close` 时取消；`prefs.memory_consolidate`（默认开）可整体关掉；`delete` 一律拒绝、最多 8 条候选、30s 墙钟、1600 output token；新 prompt 块 `memory.consolidate` / `memory.consolidate.user`（不进入系统提示）。
- **记忆使用统计与 importance 排序**（`zenagent/app/sessions/memory_usage.py`、`zenagent/agent/memory_store.py`、`zenagent/app/runtime/assembly.py`、`zenagent/app/runtime/embedding.py`、`zenagent/cli/render.py`、`zenagent/cli/tui/screens/memory_manager.py`、`zenagent/cli/rpc/ops_files.py`、`zenagent/cli/rpc/protocol/_chat.py`、`desktop/src/rpc/wire.gen.ts`、`tests/test_memory_usage.py`）：app 层观察 `tool_execution_end` 记录 `memory` / `memory_write` 的读、搜、写，追加到本机 sidecar `~/.zenagent/projects/<key>/memory-usage.jsonl`（不进 git、坏行/坏目录/写不了都降级为无统计）；kernel 的 `importance(stats, entry, now_ts=)` 按 writes 0.5 / reads 1.0 / search_hits 1.5 计分并对 `last_hit` 做 30 天半衰期，无统计回退 `updated`；系统提示的 `memory_index` 改为按 importance 排序并展示有多少条被列出（`format_memory_index(store, stats)`）；`/memory`（CLI 文本与 TUI 列表）显示 `rN wN` 后缀；RPC 新增 `memory.usage`（只读折叠 sidecar）。
- **`MemoryScope` 与 journal 会话追溯**（`zenagent/agent/memory_scope.py`、`zenagent/agent/memory_store.py`、`zenagent/tools/memory.py`、`zenagent/app/runtime/skills_recompose.py`、`tests/test_memory_scope.py`）：`MemoryScope(kind="project"|"profile", root=…)` 把记忆库位置收敛成一处，`MemoryStore(root, *, scope=None)` 接受它（`profile` 作用域 `~/.zenagent/memory` 先做地基，未开新面）。`memory_write` 的 journal `session` 改由宿主注入（`build_memory_write_tool(store, *, session=<callable>)`，runtime 传 lambda 取当前 `session.path.stem`），模型 schema 不再有可伪造的 `session` 参数；`memory` 的 `search` 结果 `details` 带命中的 id 列表。
- **记忆系统架构 review 与升级计划**（`docs/research/memory-system-architecture-review.md`、`docs/superpowers/plans/2026-12-23-memory-system-upgrade.md`）：归档 P0→P2 审查结论与实施计划。

### Changed

- **桌面对话宽度随窗口自适应，正文不再有独立阅读宽度**（`desktop/src/ui/useChatBand.ts`、`desktop/src/ui/AppFrame.tsx`、`desktop/src/ui/panes/PaneView.tsx`、`desktop/src/ui/columns.ts`、`desktop/src/styles/tokens.css`、`desktop/src/ui/chat/AssistantNodeView.module.css`）：对话栏原本是写死在 `html` 上的 760px token（可在 560–900px 间手动拖拽），拉宽窗口只会让两侧留白变宽，正文、composer、ask 卡片都不动；而正文另有一层 `--ds-chat-prose-width: 600px` 上限，段落右边缘比工具行短一截。现在对话栏由宿主（壳的中心列、分屏时每个会话 pane 的 body）实测宽度减去两侧各 24px gutter（`CHAT_GUTTER`）写入，随窗口/拖拽/折叠等比伸缩，上限 1000px（`CHAT_BAND_MAX`，避免超宽屏下 14px 正文一行拉得过长）；`--ds-chat-prose-width` 删除，段落、列表、引用、thinking 卡片与工具行共用同一条右边缘。`useChatBand` 用 callback ref + `ResizeObserver` 跟踪宿主，工作面板全屏导致中心列卸载重建时也能立刻重新发布。连带移除：`ChatWidthHandles` 组件与其样式、设置页「对话宽度」滑块、settings store 的 `chatWidth`（`zen.chat.width`）、`clampChatWidth` / `CHAT_WIDTH_*` / `--ds-chat-composer-width` / `--dsh-chat-content-width` / `--dsh-composer-card-max-width` 别名，以及三个对应 i18n 键；`chat.resizeWidth` 文案改为「调整面板宽度」（现仅用于工作面板分隔条）。`desktop/tests/columns.test.ts` 改为断言 `chatBand(900) === 852`、`chatBand(1764) === 1000` 等随宿主伸缩并封顶的取值，`desktop/tests/tokens.test.ts` 守住 token 缺省值与 gutter 常量一致；`desktop/e2e/transcript.spec.ts` 改为断言栏宽 = 中心列 − 48、正文右边缘与工具行右边缘对齐（±2px）、窗口从 1400 拉到 2000 时栏宽增长 >100px，拉到 2600 时栏宽封顶 1000px 且正文仍与工具行右缘对齐。
- **技能索引超出 hint 预算时改为只列名字，并把预算默认对齐为 12KB**（`zenagent/skills.py`、`zenagent/limits.py`、`desktop/src/dev/bridgeSettings.ts`、`docs/guide/config.md`、`docs/guide/skills-templates.md`、`tests/test_skills.py`、`tests/test_limits_rpc.py`）：`format_skill_entries` 在 hint 阶梯（`description_chars` → 70 → 55 → 40）都放不下时，不再截断名字并显示 `... more skills omitted`，而是退回每个技能一行 `- 名字`（全部名字可见，正文用 `read_skill` 读）；只有名字列表也放不下才截断。`[limits.skills].max_index_bytes` 默认 16384 → 12288（对齐模块 `MAX_INDEX_BYTES`）；194 技能的库索引 11,439 字符（~3.9k token）→ 3,626 字符（~1.0k token）。`read_skill` 文案同步；`PROMPT_VERSION 2026-12-24.2`。
- **记忆检索按词重叠打分**（`zenagent/agent/memory_store.py`、`tests/test_memory_store.py`）：`search` 从整句子串匹配改为按空白分词（≥2 字符）的 term-overlap：命中标题 `2×`、正文 `1×`，同分按 `updated` 新→旧；摘要取第一条含任一 term 的行。
- **记忆索引按字符封顶并修正预算声明**（`zenagent/agent/memory_store.py`、`zenagent/prompts/spec.py`、`tests/test_memory_store.py`、`tests/test_prompts_budget.py`）：新增 `MAX_INDEX_CHARS = 2000`，索引实际受 64 条硬上限与 2000 字符双约束（超出的尾巴提示「只列了 N 条，用 memory search」）；`memory_index` block 的 `budget_chars` 从空头的 120 改为 2200，并把 `memory_index` 纳入组合提示预算测试。索引行序由重要性（有 usage 时）或 `updated` 决定。
- **`MemoryStore` 时间戳并发安全**（`zenagent/agent/memory_store.py`、`tests/test_memory_store.py`）：`_next_timestamp` 的全进程单调秒级节流加 `threading.Lock`，并发写入（同批多个工具/线程池）不会拿到同一个时间戳。

### Fixed

- **测试把真实项目记忆库写脏**（`tests/conftest.py`、`scripts/cleanup_test_memory.py`、`tests/test_memory_cleanup_script.py`、`tests/test_memory_store.py`、`tests/test_app_commands.py`）：`conftest` 新增 autouse 守卫把项目记忆库重定向/拦截，杜绝单测写进开发者的真实 `.zenagent/memory/`；新增 `scripts/cleanup_test_memory.py` 清理历史 `source=test` 垃圾并已在本机库执行过一次（曾 81 条里 50 条是测试垃圾、挤掉 17 条真条目的索引位）。
- **记忆整合截断回复与门控范围**（`zenagent/app/sessions/memory_consolidate.py`、`tests/test_memory_consolidate.py`）：模型回复被 token 上限截断时不再整轮丢失——`parse_candidates` 支持围栏/前置文本并从截断的 JSON 数组里逐条捞回完整对象（字符串/转义感知的括号扫描）；`CONSOLIDATE_MAX_TOKENS` 800 → 1600（实测 800 多数轮被截）；门控只看**本轮**新增消息（`event.new_messages`），不再因长会话曾跨过 3 个工具轮而每次后续轮次重复触发。

## v0.22.3 — 2026-12-23

**新增 SSH 主机管理与远程执行：复用本机 `~/.ssh/config` 与系统 OpenSSH，Desktop 设置页与 `zen ssh` CLI 共享主机配置、按主机设置审批策略，Agent 按需获得 `ssh_exec` / `ssh_transfer` 专用工具；桌面会话侧栏项目分区去掉顶层折叠，改用文件夹图标 + 更大更粗的标题。**

### Added

- **SSH 主机配置与存储**（`zenagent/ssh/store.py`、`zenagent/ssh/__init__.py`、`tests/test_ssh_store.py`）：新增 `~/.zenagent/ssh.json`（`ZENAGENT_SSH_CONFIG_PATH` 可覆盖）保存主机元数据与策略，目录权限 `0700`、原子写入文件 `0600`。`SshHost` 记录 `id`、`kind`（固定 `"ssh"`，为后续 Relay 节点扩展预留）、`label`、`source`（`ssh_config` / `manual`）、`ssh_alias`、`hostname`、`user`、`port`、`identity_file`、`proxy_jump`、`description`、`default_cwd`、`enabled`、`permission`（`ask` / `auto`）、`strict_host_key`（`accept-new` / `yes`）与 `connect_timeout_s`（3–60s），校验 ID、端口与超时范围，描述归一化并截断到 160 字符；配置缺失时返回空列表，损坏或含非法/重复记录时返回非致命 `problem` 且不覆盖原文件、不暴露任何主机。
- **`~/.ssh/config` 扫描与幂等导入**（`zenagent/ssh/config_parser.py`、`tests/test_ssh_config_parser.py`）：解析具名 `Host` 别名（拆分多别名并跳过多别名中的通配模式 `*` / `?` / `!`），提取 `HostName`、`User`、`Port`、`IdentityFile`、`ProxyJump` 供预览与识别，连接行为仍交给 OpenSSH；支持有界 `Include` 展开（深度 2、防循环、忽略缺失文件）。重复导入按 `id` / `ssh_alias` 跳过已有条目并保留用户设置，新条目默认 `enabled=false`、`permission=ask`（可显式启用）；本地 `~/.ssh/config` 中已消失的别名标记为缺失，不自动删除记录。
- **OpenSSH 执行引擎**（`zenagent/ssh/runner.py`、`tests/test_ssh_runner.py`）：直接以 argv 列表调用系统 `ssh` / `scp -B`（不经过本地 shell），强制 `BatchMode=yes`、`ConnectTimeout`、`StrictHostKeyChecking`、`ServerAliveInterval=15` / `ServerAliveCountMax=3` 与 `ClearAllForwardings=yes`；POSIX 上使用 `ControlMaster=auto`、`ControlPersist=300` 与 `/tmp/za-ssh-<uid>/c-<hash>` 独占目录（`0700`、路径 <90 字节）复用连接，非 POSIX 自动降级直连。支持远端 `cwd`（`shlex.quote` 包装）、端口/私钥/`ProxyJump` 覆写、输出截断、执行超时（默认 60s / 传输 120s，上限 600s）与 abort 终止子进程；`test_ssh_host` 探测连通性并把认证失败、Host Key 失败、超时、不可达、缺少 OpenSSH 等归类；`close_control_master` 用 `ssh -O exit` 清理复用连接。
- **SSH 专用工具与按需提示词**（`zenagent/tools/ssh.py`、`zenagent/prompts/blocks/ssh_hosts.md`、`zenagent/prompts/blocks/tools/ssh_exec.md`、`ssh_transfer.md`、`zenagent/prompts/spec.py`、`tests/test_ssh_tools.py`）：新增 `ssh_exec`（`host`、`command`，可选 `cwd` / `timeout`，默认 cwd 取主机 `default_cwd`）与 `ssh_transfer`（`host`、`direction: upload|download`、`local_path`、`remote_path`，可选 `recursive` / `timeout`；本地相对路径按会话 cwd、远端相对路径按 `default_cwd` 解析）。仅接受已启用的托管主机，否则报错并列出可用主机；新增可选 `ssh_hosts` prompt block（1500 字符预算，紧凑列出 id、名称、用途、默认目录与权限，超长截断），未启用任何主机时不注册工具、不注入提示块，静态工具集与 golden 保持不变（`tests/golden/prompts/tools.json`）。
- **运行时挂载、热刷新与子代理**（`zenagent/app/runtime/skills_recompose.py`、`zenagent/app/runtime/embedding.py`、`zenagent/subagent/policy.py`、`tests/test_ssh_runtime.py`）：`recompose` 按 `enabled_ssh_hosts()` 的结果动态挂载 / 卸载两个工具并同步系统提示中的主机清单；RPC 变更配置后调用 `refresh_ssh_hosts` 重建工具与提示（流式回答期间跳过，避免一轮运行中途更换工具）；子代理沿用同一套 `PermissionGate` 约束，并在其系统提示中追加相同的 `ssh_hosts` 块。
- **权限与远程安全护栏**（`zenagent/app/permissions.py`、`zenagent/app/safety.py`、`tests/test_ssh_permissions.py`）：`ssh_exec` / `ssh_transfer` 接入 `PermissionGate`，审批目标按精确命令 / 传输方向绑定（`ssh_exec:<host>:<command>`、`ssh_transfer:<host>:<direction>`）；未知或未启用主机、`plan` / `--read-only` 模式直接拒绝。`ssh_exec` 复用灾难性命令硬拒绝（即使主机 / 会话为 auto 或 `--yes`，除非显式 `--allow-dangerous`）与远程破坏性命令二次确认（`sudo`、`git reset --hard`、`curl | sh` 等，ask 模式下即使主机 `permission=auto` 也确认）；`ssh_transfer` 上传命中受保护凭证路径（`~/.ssh`、`.aws`、`.kube` 等，含 symlink）硬拒绝，项目 `.env` 保留正常上传，下载写入工作区外或受保护路径沿用现有确认 / 自动加载代码拒绝策略。主机 `permission=auto` 放行常规调用，`ask` 主机按会话模式弹审批或在 headless 无 `--yes` 时拒绝。`~/.ssh` 的本地沙箱封锁保持不变，不向模型暴露私钥或明文密码。
- **`zen ssh` CLI**（`zenagent/cli/sshcmd.py`、`zenagent/cli/main.py`、`tests/test_cli_ssh.py`）：新增 `zen ssh [list [--json]]`、`import [--config PATH] [--enable]`、`add <id> --host … [--user --port --identity --proxy-jump --cwd --desc --label --permission ask|auto --enable]`、`edit <id> …`、`enable <id>`、`disable <id>`、`remove <id>`、`test <id>`，与 Desktop 共用 `~/.zenagent/ssh.json`；禁用或删除时清理对应 ControlMaster，`test` 输出延迟或分类错误，所有命令均不修改 `~/.ssh/config`。
- **SSH RPC 与 Desktop 设置页**（`zenagent/cli/rpc/ops_ssh.py`、`zenagent/cli/rpc/protocol/_chat.py`、`_views.py`、`desktop/src/rpc/wire.gen.ts`、`desktop/src/ui/pages/SshSettings.tsx`、`SshSettings.module.css`、`settingsNav.tsx`、`SettingsPage.tsx`、`desktop/src/i18n/messages-settings.ts`、`tests/test_rpc_ssh.py`）：新增带类型的 `ssh` RPC 域（`list` / `scan` / `import` / `save` / `toggle` / `remove` / `test`），返回 `hosts`、`ssh_config_path`、`ssh_available`、`problem` 与扫描候选 / 已导入标记；Settings 的 Resources 分组新增「SSH 主机」页，支持扫描 `~/.ssh/config` 后勾选导入（已导入项禁用并标注）、手动添加 / 编辑 / 启用开关 / 二次确认删除、内联测试连接（成功显示延迟、失败显示归类原因）、来源 / 权限 / 本地别名缺失徽标，以及 `ssh` 不在 PATH 或 `ssh.json` 损坏时的顶部提示。表单可配置 id、名称、来源（`ssh_config` 别名或 manual）、主机地址 / 用户名 / 端口 / 私钥路径 / `ProxyJump`、默认远程目录、用途备注、权限策略、Host Key 策略与连接超时；保存 / 切换 / 删除后面板通过 `refresh_ssh_hosts` 热刷新活跃会话。
- **设计与计划文档**（`docs/superpowers/specs/2026-12-22-ssh-management-design.md`、`docs/superpowers/plans/2026-12-22-ssh-management.md`）：归档方案 A（系统 OpenSSH + ControlMaster + 独立配置 / 专用工具）的设计规格与实施计划，以及 8 个 SSH 相关测试模块（41 个测试函数）。

### Changed

- **会话侧栏的项目分区不再折叠**（`desktop/src/ui/SidebarCoding.tsx`、`desktop/src/ui/Sidebar.module.css`、`desktop/src/i18n/messages.ts`）：顶层「项目」去掉折叠按钮与旧版持久化的折叠状态（不再读写 `zen.sidebar.sections`），只保留标签与「新建项目 / 更多操作」；每个项目仍可点击标题折叠/展开。
- **项目标题改为文件夹图标与更醒目的标题**（`desktop/src/ui/SidebarCoding.tsx`、`desktop/src/ui/Sidebar.module.css`）：每个 project 左侧只保留文件夹图标（去掉倒V形展开箭头），标题字号 13px → 14px、字重 600 → 700；会话行缩进与树状引导线重新对齐到文件夹图标下方，长名称继续省略号截断。
- **守卫**（`desktop/e2e/layout.spec.ts`）：断言项目标题只含文件夹图标、字号/字重，以及旧折叠状态不会隐藏项目；顶层分区无折叠按钮且保留两个操作键，单个项目仍可独立折叠。
- **桌面端 provider 重试次数 3 → 10**（`desktop/src/state/prefs.ts`、`desktop/tests/prefs.test.ts`）：桌面端启动子进程时的 `--retries` 从 3 提升到 10，即最多 1 次首次请求 + 10 次额外尝试。

### Fixed

- **OpenCode Go 共享连接池泄漏导致 `PoolTimeout`**（`zenagent/providers/registry.py`、`zenagent/providers/transport.py`、`tests/test_registry.py`、`tests/test_transport.py`）：`safe_stream` 在交付 `done/error` 终态事件前关闭底层 async generator，使 adapter 的 `response.aclose()` 及时运行；经 HTTP 代理时 CONNECT/TLS 失败留下、已不被任何请求引用的 `ACTIVE` 连接也会在 transport 错误后被回收。修复前每轮流式请求及每次建立失败各占用一个连接位，默认上限 100 耗尽后所有请求持续 `PoolTimeout` 并重试失败；重启进程会清空连接池，故表现为又能用一段时间。实测连续多轮真实 OpenCode Go 请求（含重试）后池内活跃连接为 0。
- **SSH 工具 golden 与 RPC 契约补齐**（`scripts/prompt_goldens.py`、`tests/golden/prompts/tools.json`、`desktop/src/rpc/types.ts`）：prompt golden 采集补上 `build_ssh_tools()`，刷新 `ssh_exec` / `ssh_transfer` 的字符数；Desktop `REQUEST_KINDS` 补上 `ssh`，修复 v0.22.3 CI 的三处漂移失败。
- **SSH RPC 字段与 `ssh_config` 解析值展示**（`zenagent/cli/rpc/ops_ssh.py`、`zenagent/cli/rpc/protocol/_chat.py`、`_views.py`、`desktop/src/rpc/wire.gen.ts`、`desktop/src/ui/pages/SshSettings.tsx`、`tests/test_rpc_ssh.py`）：`ssh toggle` / `remove` / `test` 的请求字段由 `id` 统一为 `host_id`；`ssh list` 为 `ssh_config` 来源主机补充 `resolved_hostname` / `resolved_user` / `resolved_port` / `resolved_identity_file` / `resolved_proxy_jump`，设置页据此显示连接摘要，并在编辑表单中以解析值作为占位提示（显式覆写仍为空）。

## v0.22.2 — 2026-12-22

**桌面顶栏能拖了（会话标题悬停热区 + `deep` 拖区）；Swarm 升级：协调规模/停滞监测规则、零 token 停滞监控，以及桌面端交互式实时拓扑图与 Timeline 统一分栏视图。**

### Added

- **Swarm 规模/协作规则与零 token 停滞监控**（`zenagent/prompts/blocks/swarm_coordinator.md`、`zenagent/swarm/runtime.py`、`tests/swarm/test_runtime_and_tools.py`）：Coordinator 提示词吸收成员规模约束与交接协作纪律；`SwarmSession` 新增确定性零 token 停滞监测（后台轻量巡检活跃 worker，无需独立 LLM monitor，发现长时间静默自动向 Coordinator 上报）。
- **Swarm 实时调度拓扑图与统一分栏视图**（`desktop/src/ui/rightbar/SwarmGraphView.tsx`、`SwarmPanel.tsx`、`swarmGraphLayout.ts`、`desktop/src/i18n/messages-swarm.ts`、`desktop/tests/swarmPanel.test.ts`）：
  - 拓扑画布支持分层布局、成员状态富卡片（角色/模型/状态/简述/最近动态）、可点击的 `@handoff` 交接连线与 `×N` 次数徽标，以及缩放/适应画布（`Fit / - / % / +`、拖拽平移、`Ctrl/Cmd+滚轮` 缩放）。
  - 合并原 `Timeline / Graph` 双标签为统一自适应分栏：宽栏（`>= 760px`）左图右 `Dispatch Timeline`，窄栏（`< 760px`）上方可折叠拓扑图、下方 Timeline；点击任意节点或交接连线即可在右侧过滤对应消息，并展示聚焦操作栏（任务简述、`看完整转录`、`@<name> 发言`、`销毁`、`显示全部`）。
- **Antigravity Swarm 参考调研与中文翻译**（`docs/research/antigravity-swarm-skills/`）：归档并翻译全部 6 份 Swarm skill 文档与演进说明。
- **会话标题热区**（`desktop/src/ui/ConversationTopbar.tsx`）：鼠标移到会话标题文字上时出现一块贴着文字的底块与「双击重命名」提示（`topbar.dblclickRename`，zh/en 双语），双击进入就地改名输入框；热区块 `.titleHotzone` 标注 `data-tauri-drag-region="false"`，底块只包住标题文字（按钮自带 `max-width:100%` + 省略号），不会占满中间栏。
- **顶栏 `deep` 拖区**：`.root` 改为 `data-tauri-drag-region="deep"`，去掉中间几层的裸属性，整条顶栏处处可拖（含面包屑之间的空隙、伸缩标题右侧的空白、右侧按钮组周围），Settings 页的 `.navTop` 同步改为 `"deep"`。`base.css` 的拖区选择器改为 `[data-tauri-drag-region]:not([data-tauri-drag-region='false']) { app-region: drag }` + `[data-tauri-drag-region='false'] { app-region: no-drag }`，修掉 `="false"` 仍被匹配成 `drag` 的问题（Windows WebView2 non-client 区会吞掉点击/悬停）。
- **守卫**：`desktop/tests/titleHotzone.test.ts`（7 条源码断言）与 `desktop/e2e/topbar-drag-region.spec.ts`（把 Tauri 2.12.5 `drag.js` 的 `isDragRegion` 复制进页面，扫整条顶栏断言「除按钮与标题热区外处处 drag」，并验证标题按钮 `data-tauri-drag-region="false"`、双击可改名）。

### Fixed

- **Swarm 拓扑图宽栏闪烁、节点重叠与无关连线徽标误导**（`desktop/src/ui/rightbar/SwarmGraphView.tsx`、`SwarmGraphView.module.css`、`SwarmPanel.tsx`、`swarmGraphLayout.ts`）：`ResizeObserver` 改为监听外层稳定容器避免宽/窄切换抖动；节点补齐 `box-sizing: border-box` 并增大行列间距与弧线拱高以消除卡片和连线重叠；选中单个成员时同步将无关连线上的 `×N` 徽标置灰（`data-dimmed`）。
- **整条顶栏拖不动窗口**：Tauri 2 的 `data-tauri-drag-region` 裸属性只在 mousedown 的直接目标是该元素自身时生效；顶栏中间是 `flex: 1 1 auto` 的 `h1.titleHeading`，鼠标点上去会命中它，往上走遇到 `titleWrap` 的裸属性但目标不是自身，判定为拖区失败。改用 `"deep"` 后整条顶栏（除标题热区与按钮）都是拖区。
- **键盘 Enter/Space 改名**：标题按钮保留 `onClick`（键盘激活按钮只走 `click`），双击仍是主入口；提示气泡移到 `.titleHotzone` 内、按钮外，`[data-topbar-title]` 的 `textContent` 仍只有会话标题（Playwright `toHaveText` 比对 `textContent`，`aria-hidden` 不算数），不会打翻 e2e。
- **输入框拖动**：改名输入框带 `data-tauri-drag-region="false"`；`.titleWrap` 不再 `overflow: hidden`（否则悬停提示被裁），省略号改由标题按钮自身承担。

## v0.22.1 — 2026-12-21

**Provider Router：按任务难度把委派工作（subagent / Swarm 成员）路由到三档模型，主 Agent 永远留在会话所选模型上。**

### Added
- `zenagent/providers/router.py`：`ProviderRouter`（`fast` / `balanced` / `strong` → `provider/model-id`，带优雅回退与 `strict` 模式）、`RouterConfig`、`RouteDecision`。
- `~/.zenagent/config.toml` 新增全局唯一（global-only）的 `[router]` 表；`upsert_router_config` 外科式 TOML 写入（保留注释与无关表）。
- `subagent` 与 `swarm`（`action="add"` / `"model"`）新增 `tier` 参数；`model="fast"` 这类误填会归一化为 `tier`。
- Swarm `MemberRecord.tier` / `route_fallback` 与 wire 类型同步；`active="model"` 切档为严格模式，不可用时返回 tool error 且不重启 worker。
- 动态提示词：Router 开启时注入 `system.subagent_router` 块，Coordinator / Worker 模板通过 `model_choice_guidance` / `helper_tier_note` 槽位给出分档指引；开关后空闲时重组系统提示。
- RPC `providers op=router_get|router_save`、进程内 Bot 槽位热重载、TUI `/router [on|off]` 命令。
- Desktop 设置页新增「模型路由」卡片（启用开关 + 三档全局模型下拉 + 缺 Key/失效提示）、Swarm 成员 tier 徽标。

### Fixed
- Provider Router 首版边界修复：`swarm(action="model", model="strong")` 走严格模式；Desktop 缺 Key 内置 Provider 误报 `stale`、项目级覆写内置 Provider 被误过滤；保存失败时 UI 回滚；组/自身切档返回实际解析模型；TUI `/router` 状态补上缺 Key/未在目录提示。

## v0.22.0 — 2026-12-21

**三层 Harness 补齐：Bot（`zen bot`，把同一个 agent 接到飞书/钉钉/桌面）与 Coding Swarm（`/swarm`，多 worker 各居 worktree 协作），外加架构评估后的六批 P1 加固。**

### Added

- **Bot 体系（`zenagent/bot/`，可选依赖 `[bot]`）**：每个 bot 一份 `bot.yaml`（`BotSpec`），`zen bot init/up/triggers/status/logs/approve/test` 覆盖生成模板、起本地网关、查触发器、看审计、批票据与离线演练；`BotGateway` 把每个会话托成一个 slot，`BotRouter` 用五段式 `SessionKey` 定路由，渠道适配器把平台差异挡在信封（`InboundEnvelope`）之外——已实现飞书、钉钉与 mock 三类；`AdaptiveThrottler` 把流式增量投影成卡片。无人值守默认只读：`read_only` 硬拒绝写工具，`approval.mode=ask` 把需要确认的调用开成可持久化的票据（`ApprovalService`、`ApprovalTicket`），控制面走 Unix socket；`TriggerScheduler` 按 cron（带时区）触发，身份按 `(bot_id, trigger_id)` 复合作用域；`DelegationGuard` 限制 bot 调 bot 的跳数与预占，`QuotaGuard` 记每轮增量。桌面端由 `InProcessBotHost` 把网关托在 RpcHost 里，`bot` 请求族 + `bot_event` 推送驱动三栏 Bot 工作台（团队/待审批/协作大厅/编辑器）。凭据只以 `env:` / `file:` / `secret://` 引用出现。详见 [Bot 指南](docs/guide/bot.md)。
- **Coding Swarm（`zenagent/swarm/` + `/swarm`）**：在 Coding 会话里按需激活多 Agent 编队——未激活时零工具、零提示词开销。`SwarmSession` 管成员状态机与唤醒，`BoardStore` 是只追加的共享消息板，`SwarmWorkspaceManager` 提供 inherit / share / branch 三种隔离（含对 git 错误 fail-closed 的脏检查），四个工具 `swarm` / `post_message` / `read_board` / `swarm_wait` 实现协调协议；`@name` / `@all` 唤醒零成本休眠的 worker，`swarm_wait` 可被用户消息中断而不停掉 worker；worker 的异常与终局自动发帖上报 owner；成员支持运行中热切换模型与 `resume` 原地复活。app 侧经 `AppSwarmBridge`（`zenagent/app/swarm_wiring.py`）挂卸工具与审批归属（`swarm:<name>`），RPC 增加 `swarm_*` 请求族与四种事件，桌面端新增 RightPanel Swarm 标签（实时板面、花名册、审批徽标、Dispatch Timeline 卡片）。详见 [三层 Harness](docs/internals/three-layer-harness.md) 第 5 节。
- **Bot / Swarm 的分层与门禁**：`tests/test_layering.py` 新增 `test_app_never_imports_bot`、`test_bot_never_imports_cli`、`test_swarm_never_imports_app_or_cli`、`test_subagent_never_imports_app_or_cli`；`check.sh` 安装 `[bot]` extra；提示词进 golden；`docs/internals/three-layer-harness.md` 记录三层如何逐层长出、各自新增什么、复用什么。

### Added — 架构评估后的六批 P1 加固

**Provider 终态与上下文计量、压缩块提交一致性、MCP/辅助进程安全边界、ACP/Job 归属隔离、Bot 触发器与委派控制面的多租户正确性，以及架构事实源与门禁收敛。**

- **统一上下文占用计算（`zenagent/context_budget.py`）**：`context_occupancy` 按 provider dialect 解释 `Usage`（OpenAI/Gemini 的 `input` 已含 cache，Anthropic 另加 `cache_read + cache_write`），并计入 output 与最后一条 assistant 之后的完整 trailing 消息。`ContextGuard`、`token_estimate` 和自动压缩共用同一口径；`ContextGuard.last_usage_api` 在跨 provider 切换、续用旧会话与 compaction 后仍按产生该 usage 的模型解释。
- **压缩块提交协议**：`compaction` 边界可带 `pending` / `commitId`，summary 与 tail 全部落盘后追加 `compaction_commit`；回放只采用有匹配提交标记的边界，未提交块回退到上一个已提交边界。`compaction_commit` 进入 records 已知类型和 transcript rewrite 保留集。

### Fixed

- **Provider 终态语义**：无工具调用的 `length` 不再记为 `stop`；OpenAI 顶层 error chunk、缺失 `finish_reason`、Google `SAFETY` / `OTHER` / 缺失 `finishReason` 都成为 sticky error，且不会被后续 `STOP` 覆盖。
- **上下文压缩的计量与崩溃一致性**：修复 cache 重复计数/漏计、mid-run 工具结果漏算（改用不裁剪的 `estimate_prompt_tokens`），以及压缩块部分写入后被后续消息"凑够条数"误判为完整的问题。边界与提交记录使用严格写入（`Session.append_meta_strict`），写完后再校验 replay 与 `[summary, *tail]` 一致；失败不会被报告为成功。
- **Job / ACP 归属隔离**：`JobManager.wait` 只看到当前 run 的作业与本 owner 的已知 id；ACP `Connection.request` / `cancel_pending` 支持按 session scope，权限与 elicitation 请求只被本会话取消，`AcpSession.cancel` 不再误拒绝并行会话。
- **MCP 信任与辅助进程环境**：所有 MCP 工具默认 `approval="write"`，服务端 `readOnlyHint` 仅作展示；项目层未信任服务器过滤覆盖 stdio 与 HTTP。MCP stdio、LSP、`gh` 子进程改用 `command_env` 去敏，MCP 显式配置的 env 与 GitHub 认证变量按白名单保留；去敏后缀补上 `_TOKEN` / `_PASSPHRASE`，并补上企业版 GitHub token。
- **自动加载路径与凭据举报**：`auto` 模式对扩展/插件自动加载路径无条件拒绝，即使自定义 state dir 或目录/文件 symlink 绕过；受保护文件补上 `gh hosts.yml`、Codex 与 Claude 凭据。
- **Bot 触发器**：active 状态、anchor、busy 判断与幂等 key 全部使用 `(bot_id, trigger_id)` 复合作用域；日历 schedule 用 TriggerSpec 的 `ZoneInfo` 时区计算（DST gap 跳过，interval 保持原有本地时钟语义）；`tick_once` 并发分派 due items；`failed:` / `skipped:` outcome 不再记为 completed；启动时只回收本调度器作用域内超时的 stale running，取消等待 semaphore 的任务也会落成 cancelled。
- **Bot 控制面**：每轮重建 delegation 默认上下文并随子轮 `tokens_used` 扣减剩余预算；quota 账本只记录本轮增量（resumed slot 以既有 transcript 为 baseline）；`ask_approval` 即使 Bot 配置为 `approval.mode=auto` 也强制进入 gate 的 ask 模式，同时保留 `read_only` 硬拒绝并在结束后还原；同一 delegation session 串行执行，setup 失败会释放 slot、恢复 hook/gate，缺少 permission gate 时 fail-closed。
- **点击后的提示不再钉住**（`desktop/src/ui/primitives.module.css`）：`Tooltip` 原按 `:focus-within` 显示，鼠标点过一个带提示的键后焦点留在键上，提示便一直盖在刚打开的内容上——图标列键的名字压在面板列表的第一行。现在只在指针悬停或焦点来自键盘（`:has(:focus-visible)`）时显示。

### Changed

- **桌面侧栏改为「图标列 + 面板」两列**（`desktop/src/ui/Rail.tsx`、`Sidebar.tsx`、`SidebarCoding.tsx`、`AppFrame.tsx`、`columns.ts`）：窗口左缘新增 48px 的目的地图标列——会话、自动化、Bot，底部是通知与设置，macOS 上顶部带品牌标记；原侧栏成为它右边的面板（默认 280，范围 240–520），标题行是「会话」与新建键，其下是就地过滤框和单行会话列表（标题 + 行尾紧凑时间，悬停时让位给行菜单），项目用引导线代替文件夹图标，折叠的项目显示条数；「打开会话文件 / 导出」收进项目分区的「更多操作」菜单，重复的新建入口与随旧结构失效的样式一并移除。⌘B 现在只折叠面板、保留图标列；⌘N 新建会话（设置页与分离会话窗口除外）。对下游壳：`features.pluginsNav` 只管 Overview 启动器里的插件入口，插件不再默认出现在侧栏，新增 `features.pluginsRail`（默认关）把它钉到图标列；`slots.sidebarBody` / `slots.sidebarFooter` 落在面板上；顶栏左槽宽度改读 `AppFrame` 发布的 `--ds-left-track`。
- **面板随图标列的目的地切换**（`Sidebar.tsx`、`PanelParts.tsx`、`SidebarAutomations.tsx`、`SidebarBots.tsx`、`state/automationsSelection.ts`）：图标列选中的目的地决定它右边的面板显示什么——会话是会话列表，自动化是按紧急程度分组的任务列表（单行：状态点、标题、行尾下一次时间；指针到达时让位给「立即运行 / 查看」与菜单，删除在行内二次确认），Bot 是待审批、# 协作大厅与团队成员。三个列表共用一套标题行（名称 + `+`）、就地过滤框和状态行（运行数、待审批数、调度器是否在本窗口），点击图标列上当前的目的地一律展开折叠的面板。自动化页由单列调度板改为中间的「概览」——24 小时时间轨、需要关注的任务及其失败缘由（面板里的单行放不下的那句）、通知与模板——选中任务后换成该任务的详情；Bot 页去掉自带的成员列，两个页面自带的「返回会话」一并移除，回会话统一走图标列。⌘N 在任何目的地都新建会话。主题切换键（外观：浅色 → 深色 → 跟随系统）从面板页脚挪到图标列底部、设置键上方，面板页脚只留状态行。对下游壳：提供 `slots.sidebarBody` 时，面板在每个视图都显示下游的列表。
- **MCP 默认权限收紧**：依赖服务端 `readOnlyHint` 自动放行的只读/plan 会话需要改为显式审批；这是安全修复，不是行为兼容保留。
- **子进程环境去敏范围扩大**：以 `_TOKEN` / `_PASSPHRASE` 结尾的被继承环境变量会被剥离；自定义工具若依赖此类 token，应通过 `ZENAGENT_PASSTHROUGH_ENV` 或对应工具的 passthrough 显式放行。
- **架构治理与门禁**：现行架构叙事纳入 `zenagent/bot/`（七层依赖、模块表与文件索引），`docs/arch-gov` 与旧交互式架构图标记 SUPERSEDED；README、中文 README、file-map、RPC SDK 与 frontend-matrix 的命令数统一为 60；`check_shape` 对 `cx>30` 但未登记的函数直接判红并补齐 14 条既有债务登记；`check.sh` 安装 `[bot]` extra，CI 矩阵补 Python 3.12，tag/手工发布前重跑同一门禁。
- **桌面设计语言（Lumen）按 Linear 的工艺收敛**（`desktop/src/styles/tokens.css`、`themes.css`、`desktop/src/ui/**/*.module.css`、`scripts/check-style-elevation.mjs`、`scripts/check-style-mix.mjs`、`scripts/check-style-motion.mjs`）：深度收敛为五档命名阴影（`--ds-shadow-soft/thumb/raised/canvas/knob`），只有悬浮面投影——按钮全部压平、选中行改为色调、圆环与分隔线一律无模糊的扁平层，按钮/按键的 `--ds-shadow-button*`、`--ds-shadow-key*`、`--ds-shadow-panel`、`--ds-shadow-composer` 与 `--dsw-elevation-*` 退役；过渡只允许动画 `opacity`/`transform`/颜色，不再动画布局属性与 `box-shadow`，弹簧曲线只留给会「落定」的几何（面板滑入、菜单、开关滑块、发送键），用量 44→17；圆角分为三档语义——胶囊只属于「灯」（状态点、芯片、开关轨道、发送键），按钮与输入框统一为 `--ds-radius-control`（原胶囊 30 处与 6px `small` 27 处归位）；字号地板升到 11：`--ds-font-10` 删除，228 处声明按角色改位（可点击/行名 13、描述与分组标签 12、时间戳/计数/快捷键提示 11），Git 面板的 4 条与 MCP 设置来源/覆盖标签的全大写改为句式（仅协议标签保留大写缩写），正文列新增 `--ds-chat-prose-width: 600px`（段落/列表/引用收窄，代码块/表格/图片保持 760 整栏）；所有 `color-mix` 统一为 `in oklab`（极性空间 `oklch` 对近中性色携带 `none` 色相，实测使深色表面偏棕，故弃用）；层级阶梯新增 `--ds-z-behind`（垫在自身表面之下的光晕层）；新增第五套命名配色 **Linear**（靛蓝 `#5e6ad2` + 纸白/近黑中性色，主按钮用墨色，标签阶梯明暗两侧均 ≥ 4.5:1 并由 `labelContrast.test.ts` 守住）。新增 `lint:elevation` 与 `lint:mix` 两个守卫并接入 `check-desktop.sh`，动效守卫增加两条预算（可动画属性集合、禁布局属性），守卫与单测共 788 项、e2e 183 项通过。
- **配置与架构文档**：新增 [架构评估](docs/reviews/2026-12-18-architecture-assessment.md) 及 Wave 1–6 实施计划；尚遗留的 P1（桌面 Tauri 边界、Bot 委派预算的原子预占/清理余项、Job/subagent 生命周期等）继续跟踪。

## v0.21.5 — 2026-12-15

**修复桌面端粘贴图片「输入框能显示、发出后却没到 Agent」：只有图片没有文字的消息不再被 RPC 拒绝；回合进行中的 follow_up 现在携带附件。**

### Fixed

- **无文字图片消息被 RPC 拒绝（`zenagent/cli/rpc/server.py`、`zenagent/agent/agent.py`）**：桌面端在「有文字或图片」时都允许发送，而 `prompt` 的处理分支只看 `text.strip()`，空文本直接回 `error: "prompt needs text"` —— 整条消息（含 `data:` 图片）被拒，且桌面端在发送前已清空附件，粘贴的截图就此消失。现仅当文字与图片**都**为空时才拒绝；`Agent.prompt` 对纯图片消息不再拼接空的 `TextContent` 块。prompt 分发抽为模块级 `_prompt_request()`，`RpcServer` 结构预算随之回落（wmc 532→529）。
- **回合进行中的 follow_up 丢图（`zenagent/cli/rpc/protocol/_chat.py`、`server.py`、`desktop/src/state/turnSlice.ts`）**：busy 时回车走 `follow_up`，payload 只有文本，附件留在输入框里永不发送。`follow_up` 新增可选 `images`（`FollowUpRequest`，`desktop/src/rpc/wire.gen.ts` 同步）；引擎的 continuation 通道是纯文本，因此带图的 follow-up 改入 `queue_follow_up` 的队列车道，作为下一回合整条投递。桌面端被拒时把文字与图片原样放回输入框。
- **实时气泡与快照一致（`zenagent/cli/rpc/codec.py`）**：事件里的用户消息文本给图片块输出 `[image <mime>]`，与 transcript 快照（`views._text_of`）一致——否则纯图片回合的实时气泡是空的。

## v0.21.4 — 2026-12-15

**重做 Model Provider 配置体系与桌面端设置页：支持在 UI 中新增/编辑/删除自定义服务商，自由修改内置服务商的 Base URL 与模型列表并支持一键恢复默认，配合局部安全写回与多会话热重载。**

### Model Provider 自定义与热重载

- **配置模型放宽与内置整表覆写（`zenagent/providers/catalog.py`、`zenagent/config.py`）**：`config.toml` 中的模型条目只填 `id` 即可生效（默认 `context_window = 128000`、`max_tokens = 16384`、`reasoning = false`）；`[providers.<id>]` 支持 `models` 列表覆写，且同名内置模型自动继承官方 `compat`、`cost`、`default` 与独立 `base_url`；全局与项目级 `.zenagent/config.toml` 的 `provider_overrides` 改为按字段合并。
- **局部安全 TOML 持久化（`zenagent/providers/config_store.py`）**：新增原子化读写接口，仅重写目标 `[providers.<id>]` 与 `[providers.custom.<id>]` 及其嵌套子表，完整保留 `config.toml` 中的注释、空行与其他配置段；自动生成 ASCII ID 与 `ZEN_CUSTOM_*_API_KEY` 隔离键名，密钥仍只保存于 `settings.json`。
- **协议感知的 `/models` 拉取与免 Key 探测（`zenagent/providers/discover.py`、`zenagent/app/probes.py`）**：按 OpenAI / Anthropic / Google 协议查询上游 `/models` 端点（不支持时优雅降级提示手动输入）；`probe_model_provider` 支持免 Key 自定义服务商（如 Ollama / vLLM）的连通性测试。
- **流式安全热重载与 RPC（`zenagent/app/runtime/provider_reload.py`、`zenagent/cli/rpc/ops_providers.py`）**：新增 `providers` RPC 协议组（`list` / `save` / `delete` / `reset` / `fetch_models`），保存或删除后广播刷新全部常驻 Slot；若会话正在流式输出，则延后至本轮结束后再重绑激活模型并同步 `thinking` 与 `session_id`。
- **设置页 UI 重做（`desktop/src/ui/pages/ModelSettings.tsx`、`ProviderEditor.tsx`、`ModelListEditor.tsx`、`AddProviderPanel.tsx`）**：主列表只展示已配置/已自定义的 Provider，支持卡片内联展开编辑 URL、Key、模型列表（快速添加、高级参数、拉取勾选）与恢复默认/移除/删除；底部「添加新 Provider」提供「内置服务商 / 自定义服务商」双 Tab 创建面板。

## v0.21.3 — 2026-12-15

**AGT 启发的 Runtime 治理加固（零新增第三方依赖）：quote-aware shell 解析、fail-closed hook 与策略审计、MCP 投毒/漂移防护、声明式参数策略。同版把 `zenagent/app/` 整理成 5 个子包，并补全 App SDK 顶层懒加载门面。**

### Runtime 治理加固（AGT-inspired）

- **P0 — 引号感知的 shell 命令解析（`zenagent/app/shell_parse.py`）**：新增纯 stdlib 的 tokenizer / wrapper stripper / rm analyzer；`permissions.py` 与 `safety.py` 的破坏性 rm 判定统一改用它，正确处理引号、注释、`--`、重定向、`$(...)` 命令替换与 `env`/`sudo`/`timeout` 等 wrapper 链，消除 `echo "rm -rf /"` 一类误报与 `env rm -rf /` 一类绕过。
- **P0 — Fail-closed 工具 hook 与策略审计**：`before_tool_call` / `after_tool_call` 抛错时工具调用明确拒绝（fail-closed）；`PermissionGate` / `PermissionBroker` 输出结构化 `policy` 决策（decision / risk / rule / reason），工具结果和 `TraceRecorder`（`record_policy` 及 `policy_*` 字段）留下可追溯审计，允许/确认/拒绝全覆盖。
- **P1 — MCP 安全护栏（`zenagent/mcp/guard.py`）**：静态工具投毒扫描（不可见 Unicode、prompt injection、凭据诱导）、按会话的 description/schema/readOnlyHint 指纹漂移检测、响应侧密钥外泄提示；风险工具默认降到确认，`[policy] mcp_strict = true` 直接隔离高危工具，schema 漂移令既有 `always` 授权失效。
- **P2 — 声明式参数策略与离线 lint**：`[policy]` / `[[policy.rules]]` 支持 tool + arg 的 `pattern`/`regex` 匹配与 `refuse` / `confirm` / `allow` 三种 action（confirm 可 `enforce_in_auto`）；项目配置只能收紧、不能放宽（禁止项目 `allow`、不能关掉全局 `mcp_strict`）；`zen doctor` 增加离线策略检查与影子规则告警；新增 4 个对抗性回归测试模块（shell parser、policy audit、MCP guard、policy rules）。

### `zenagent/app/` 子包整理

- 新建 `commands/`、`goal/`、`automation/`、`runtime/`、`sessions/` 五个子包（`__init__.py` 只含 docstring），根目录 28 个 `.py`，删除 4 个旧 re-export 垫片。
- 原 14 个顶层懒加载符号保持兼容，并新增 6 个 App SDK 公开入口（`ZenAppSpec`、`AppCommandSpec`、`ExtRpcError`、`AgentProfile`、`CommandResult`、`prepare`），共 20 个，全部懒加载。
- `docs/guide/*`、`docs/internals/*` 与 `examples/*` 同步新路径；`tests/test_layering.py` 锁定 76 文件布局，`tests/test_docs_paths.py` 的路径门禁覆盖 `docs/guide` 与无 `.py` 后缀的 `path.symbol` 引用。

## v0.21.2 — 2026-12-14

**Subagent 升级为一等独立子系统，解决长任务 900s 误杀与上下文溢出，并开放 `resume` / `steer` 控制面。**

- **独立子系统与命名统一（`zenagent/subagent/`）**：抽立顶层包 `zenagent/subagent/`，彻底去 `task` 化改名（`subagent`、`subagent_control`、`sub_N`、`<subagent-result>`、`[subagent]`、`subagents/`、`/subagents` 命令）；`wait` 与 `/jobs` 回归纯 bash 后台作业。通过 `BackgroundResultSource` 反转 `agent ↔ subagent` 依赖，保持 0 循环依赖。
- **活跃度看门狗与两阶段软收尾**：默认开启 `idle_timeout_s = 300`（流式输出、工具执行、压缩与纠偏均重置计时，仅连续无进展触发中断），总挂钟 `timeout_s = 0` 默认关闭；开启总预算且到期时先进入 `wind_down_grace_s = 60` 注入收尾指令，超时未停再硬中止，且所有 `[subagent]` 参数支持热生效。
- **双保险上下文防溢出**：子代理接入纯内存 `compact_messages_in_memory`（压缩后清零 `ContextGuard.last_usage` 并遵循 `compact_threshold`），同时修复 `naive_overflow_prune` 在单 `UserMessage` 轮次下失效的问题（按原子 `AssistantMessage + ToolResultMessage` 步级裁剪）。
- **`resume` 与 `steer` 生命周期**：支持对运行中子代理 `steer` 纠偏、对已结束/中断/超时子代理 `resume` 续跑（自动补齐尾部未闭合工具调用、持久化并继承 `provider/model-id` 与保留的 `worktree` 分支）。
- **并发与后台唤醒护栏**：同步 `subagent` 支持并发执行；`MAX_AUTO_WAKES` 提升至 `16`（配合 `MAX_CHAINED_WAKES = 3` 防链式派生）；`slot_pool` 900s 空闲回收跳过有在途子代理的 slot，`automation_exec.settle()` 在复位槽位前先排空或取消归属子代理。

## v0.21.1 — 2026-12-10

**界面破坏性改动：运行中的回车键语义反转了，待投递消息合并成一张卡。**

- **Enter = 接续，⌘/Ctrl+Enter = 插话**（原先是反的）。Enter 是本轮该停时继续，
  修饰键才是"在下个步骤边界插进去"。输入框占位提示已同步。
- **两张卡合成一张**：原先"插话队列"能取回、"接续"只能清空全部，因为接续在控制器里
  只是一个计数。接续现在是待发区的第三种行，和插话一样可以**取回 / 丢弃 / 改时机**。
  `ContinuingDock` 及其 `data-continuing-dock` 锚点删除。
- **「接续」按钮移除**：不再需要在输入框里弹出一个按钮，直接按 Enter。
- **每次送达时机不一致的问题修掉了**：本轮以非正常方式结束（abort / provider error）时，
  没送出的接续原本会滞留在 agent 上、等下一次任意 turn 悄悄注入；现在和插话同规则——
  降级成可见的排队行，**不自动重发**。
- **`clear_pending()` 不再双计**：镜像行和引擎副本一直是同一条文本，此前各算一次，
  用户会看到"清空 5 条"而卡片上只有 3 行。返回值现在恒等于消失的行数。
- **`PROTOCOL_VERSION` 4 → 5**：`PendingMessage.lane` 多了 `continue`，新增
  `session pending_drop` op，`session promote` 多了可选 `to`。旧客户端握手会明确失败
  并给出诊断卡，不会静默画错。
- TUI 待发区同步显示第三组；`ctrl+x` 清三条 lane。

## v0.21.0 — 2026-12-10

**The mark is new: an isometric "ZN" cube replaces the brush yin-yang, traced
into geometry and redrawn across every icon, the docs and the app.**

**A compaction is visible while it runs — `/compact` raises its card before it
answers, the answer lands in that same card, and the status frame says when a
compaction owns the agent.**

**The work rail's fullscreen keeps the top banner and glides into place instead
of cutting.**

### Added

- **A compaction is visible from the moment it is asked（`desktop/src/state/chatStore.ts`、`sessionPanes.ts`、`turnSlice.ts`、`desktop/src/ui/chat/AuxRows.tsx`、`desktop/src/ui/composer/InputBar.tsx`、`zenagent/app/chat.py`、`zenagent/app/views.py`、`zenagent/cli/rpc/protocol/_chat.py`）.**
  - `/compact` sat still until it answered: the command is acknowledged before the compaction runs, so the transcript had no card to show for the whole wait. It raises a pending card as soon as it is asked, and the answer lands in that same card. The card survives a view switch — a `reset_transcript` keeps it, in `turnSlice.ts` — so the two entry points cannot drop the only sign that the agent is busy.
  - The status frame now carries the compaction, which is what lets the composer say a compaction owns the agent while one runs. Before it, a send went out against an agent that could not take it and the refusal was the first the person heard of it.

### Fixed

- **A refused compaction says why, and stays an answer（`zenagent/app/compaction_chat.py`、`zenagent/cli/rpc/ops_session.py`）.**
  - Each refusal carried a generic failure, so "too early", "nothing to compact" and "already running" read the same. The reason now travels with the refusal, and over RPC a refused session compact is an answer rather than an error the caller has to interpret.
- **Fullscreen swallowed the top banner and snapped instead of moving（`desktop/src/ui/AppFrame.tsx`、`AppFrame.module.css`、`styles/tokens.css`）.**
  - `hasTopbar` was `!fullscreen && …`, so entering fullscreen dropped the whole banner row and the rail took its row too: the project crumb, the sidebar/search controls and the panel toggles vanished, and the only way back out was the panel's own button or Escape. The banner is chrome, not a column — it keeps its row now (`.frame[data-has-topbar]` still reserves `auto`), and the rail sits below it.
  - The switch had no animation to speak of. `grid-template-columns` tweens only between track lists that pair up by count and type, and the fullscreen branch wrote a single `minmax(0px, 1fr)` track against the docked branch's three — an un-interpolable change, so the grid snapped in one frame. Both branches now write the same three-track shape (the first two collapse to `0px` in fullscreen), and each pane pins its own `grid-column` so the collapsed tracks cannot capture the rail via auto-placement. It glides, at `--ds-ease-settle` rather than the spring: the spring spends most of its budget in the first frames, which is why the largest geometry change the shell makes read as a cut.
  - `--ds-motion-glide` drops from 520ms to 420ms, the beat this switch actually uses; that retunes every glide in the shell (the sidebar's width, the rail's inset, the dial's entrance) by the same 100ms.
- **`desktop/e2e/git-panel.spec.ts` pinned nothing about the fullscreen rail's insets.**
  - It now asserts the settled geometry `8 x <banner height> x viewport - 16` in one poll, which covers both the frame inset and the fact that the banner row survives fullscreen.
- **The dev app kept drawing the previous Dock icon after the icon files changed（`desktop/src-tauri/build.rs`）.**
  - The bundle icon is compiled into the binary — in dev there is no `.app` for the Dock to read one from — but `tauri_build` only asks cargo to re-run for `tauri.conf.json` and `capabilities/`. Replacing `icons/icon.icns` therefore changed nothing cargo could see: `cargo run` handed back the build from before the swap, and the Dock drew the yin-yang until some unrelated Rust edit forced a rebuild. `build.rs` now declares `cargo:rerun-if-changed=icons`, so touching an icon is a rebuild. Packaging was never affected — `tauri build` reads the files when it assembles the bundle.

### Changed

- **New logo: the isometric "ZN" cube replaces the brush yin-yang（`desktop/app-icon.png`、`desktop/src-tauri/icons/`、`desktop/src/assets/app-icon.png`、`docs/public/logo.png`、`assets/logo.png`）.**
  - The source art is traced into the three solid faces it is made of and redrawn, rather than cropped from the render: a 1275px photographic PNG carries soft edges that turn to mush in a 16px frame. The cube then sits on the same 824px macOS tile of a 1024px canvas the yin-yang used, at 0.72 of the tile against the disc's 0.70 — a hexagon carries less area than a circle of the same height, so matching heights would have read lighter than the mark it replaces.
  - Every platform icon (icns, ico, the Windows square set, Android, iOS) is regenerated from `desktop/app-icon.png` with `tauri icon`. The docs hero and favicon, the in-app mark and `assets/logo.png` are drawn from the same geometry, so nothing is a re-crop of a differently-sized copy.
  - `AppMark`'s drawn fallback — what the hero shows when a stale webview cache keeps 404ing the hashed asset — is redrawn from the traced faces instead of the circle-and-dots yin-yang.
- **The running indicator is a glyph now, not a bitmap（`desktop/src/ui/RunningMark.tsx`、`desktop/src/ui/zenMark.ts`）.**
  - The mark is all ink, and the paper tile behind the app icon is the only white it has: the same PNG that read on a light theme would have been black on near-black on the dark canvas, exactly where a live turn is easiest to lose. `RunningMark` draws the faces inline with `currentColor`, the way every other glyph in the chrome does, which also keeps it sharp at the 11–12px it is actually drawn at.
  - The face geometry lives in one module both callers read, so the fallback drawing and the spinner cannot drift from each other. `desktop/src/assets/running-mark.png` goes with it.

## v0.20.3 — 2026-12-09

**The desktop stops mangling non-ASCII text in every place it clips a preview to
a character budget, and the leftmost pane — the conversation with the sidebar
collapsed, the work rail in fullscreen — sits symmetrically inside the frame.**

**A background job that finishes after its run ended now wakes the session
instead of waiting for the next user turn — and the desktop shows that work as
work: the result is a step in the turn's process group, and the overview's job
list reports each job's state and opens its own output.**

### Added

- **Finished `bash async` / `task async` output re-enters the context on its own (`zenagent/app/chat.py`, `zenagent/agent/agent.py`).**
  - A run ends as soon as the model stops calling tools, so a job started earlier and never waited for used to strand its output until the next user message. `JobManager`/`TaskManager` now fire a finish hook, and an idle `ChatController` takes the turn the result enables; a run-end check still runs first as the cheap fast path for results that landed during the turn. `zenagent/agent/loop.py` is unchanged — the loop still breaks, the controller wakes it.
  - Each result enters as a `<background-result>` block carrying an explicit "untrusted data" line, on a `UserMessage` with a new `background` flag. The payload's own tags are escaped, so job output cannot forge the block's end. It does **not** ride the steering channel: shell output dressed as something the user said invites the model to follow instructions found inside it.
  - Guards: only a `stop` ending wakes a run — an error or an abort leaves the result for the user instead of re-firing a failed request once per landing job; one user turn spends at most `Agent.MAX_AUTO_WAKES = 3` restarts (results past the budget wait for the next turn); headless hosts have no controller and are never woken.
  - `Job.delivered` / `TaskRun.delivered` (with `undelivered()` / `mark_delivered()` on both managers) keep a result from entering the context twice; jobs and task runs carry the owning run id so a second live session cannot collect the first one's output. `wait` and `kill` both count as delivery.
- **The desktop draws background work as work, not as something the user said (`zenagent/app/views.py`, `desktop/src/ui/chat/BackgroundRow.tsx`, `desktop/src/ui/rightbar/OverviewSurface.tsx`).**
  - An injected result is a `UserMessage` on the wire, so it used to render as a user bubble with the raw `<background-result>` markup in it. The view now parses the block into `background_job` / `background_status` / `background_meta` / `background_body`, and the store maps it to a work-step node. It therefore folds into the turn's process group beside the other steps — header (`后台任务 bg_7 ✓ 已完成 · exit 0 · 42.00s`) plus a monospace log tail on expand — and the raw tags never reach the conversation. `background` rows written by an older build keep the whole block in `text`, so replay still renders.
  - **One job is one card.** The dispatch row (`bash async` / `task async`) already carries the job id, so it is drawn as the job's card from the moment it starts — `后台任务 bg_7 ◐ 运行中` — and the result folds into that same row when the job reports, instead of a second card appearing at the far end of the turn. A result whose dispatch is not on screen (an older session, another transcript) stays a card of its own. The live event and the replayed transcript both go through the same pairing, in `desktop/src/state/chatStore.ts`.
  - The overview's job list was a dead end: rows carried no state and clicking one opened the terminal. Rows now show a status glyph, elapsed time (running) or duration and exit code (finished), **running work first**, and clicking a row opens that job's own output in place. Output is deliberately not in the status frame — 32 retained jobs of up to 30 KB each would bloat every push — so a new `job_output` op fetches one job's text when the row opens, which is also when it has to be current. No new i18n keys: the strings reuse the existing subagent-state and tool-state entries.
- **A result that arrived while the turn was live still drew as a user bubble（`zenagent/cli/rpc/codec.py`、`desktop/src/state/chatStore.ts`）.**
  - The transcript and the live `message_start` event are two different payloads for the same message, and only the first one was taught about `background`: the codec's projection emitted `steering` and `goal` but dropped the four new fields, and the store pushed a `user` node for **any** user-role `message_start`. A replayed session therefore showed the card while a result landing mid-turn showed the raw `<background-result>` block. Both paths now build the node through one `backgroundNode()` helper, and the projection parses the block from the whole message rather than the bounded `text` tail it keeps — that tail would have dropped the opening tag and every attribute with it.
- **The tool docs now say what waiting costs (`zenagent/prompts/blocks/tools/{wait,bash,task}.md`).**
  - `wait` states that it costs the whole turn — no tokens, no other tool — and that a finished result also arrives on its own, so it is only worth waiting when the next step depends on it. `bash` warns that a short, deterministic command is faster in the foreground. `task` says a dispatch does not need an immediate `wait`.

### Fixed

- **同时开着几个在跑的会话后，切 session 报 `The project is in use: switch to another project first`（`zenagent/app/slot_registry.py`、`zenagent/cli/rpc/slot_pool.py`、`zenagent/cli/rpc/host.py`）.**
  - 驻留槽位的上限（4）整个删掉了：开多少会话就有多少槽位，`make_room`/`SlotsBusy` 以及从它派生的 `project_busy` 拒绝路径一并移除。切 session、开项目、在忙槽位上开新会话都不再被拦，也不会再淘汰任何正在跑的槽位。
  - 内存不再靠数字封顶，而是靠空闲回收：host 每 60 秒扫一次，**没在跑、也不是当前在用**的槽位空闲满 15 分钟后关闭（`sweep_idle_slots`）；正在跑的、以及每个项目最后使用/正在看的那个槽位保持热，下次开口仍然秒回。原来的自动化暖槽回收（`evict_cold_warm_slots`）并入这一个扫描。
  - 自动化轮次不再因「槽位满」排队（那条分支随 `project_busy` 一起删除）；无人值守轮次的并发仍由 `MAX_CONCURRENT_RUNS = 1` 串行限制。
- **一次 `edit_file`/`write_file` 的卡片退回成 Input/Output 的原始 JSON，看不到改了什么（`zenagent/cli/rpc/codec.py`、`zenagent/app/records.py`、`desktop/src/ui/chat/ToolRowView.tsx`）.**
  - 实时帧把 `details` 序列化后按 4000 字符硬切（`json.dumps(details)[:4000]`）。`edit_file`/`write_file` 的 details 里带着整份 `old_text`/`new_text`，几乎必然超过这个界，切出来的是**非法 JSON**，前端 `JSON.parse` 抛错后整个 `details` 变空，`diff` 也就没了——卡片于是落到 Input/Output 兜底。改为按字段裁剪（复用 `bound_details`），发出去的永远是合法 JSON。
  - 历史回放同病：`bound_details` 超限时第一个丢的就是 `diff`，而真正占体积的 `old_text`/`new_text` 反而留着。现在先丢最大字段，`diff` 最后才丢，且丢之前先按整行缩短并置 `diff_truncated`。
  - 卡片里的 diff 正文换成 `rightbar/DiffBlock`：带新旧行号 gutter、`@@` hunk 头和 +/- 着色的 git 风格，不再是只有标记的简化版。
- **Tool cards rendered a truncated command preview as `=== ◆◆ ping.pe`（`desktop/src/shared/text.ts`、`desktop/src/state/chatStore.ts`、`desktop/src/ui/chat/ToolRowView.tsx`、`desktop/src/ui/trace/TraceRow.tsx`、`desktop/src/ui/chat/thinkingPreview.ts`、`desktop/src/ui/rightbar/MemoryPanel.tsx`、`desktop/src/ui/chat/ConversationMinimap.tsx`）.**
  - `chatStore` clipped a tool call's raw arguments with `slice(0, 137)`, and `String.prototype.slice` counts UTF-16 code units. Whenever the budget landed between the two halves of a surrogate pair — emoji, or a CJK Extension B character, both routine in Chinese prose — the kept half was a lone surrogate and every renderer drew it as a replacement character. The same `slice` idiom appeared in six other previews, so the copy-out of a command carried the damage too: this was not cosmetic. The collapsed card then falls back to `argsPreview` only when `args.command`/`args.path`/`args.query` is missing, which is why the damage showed on the JSON fallback and on any card whose summary text was cut.
  - New `shared/text.ts` clips by **code point** (`clip`, `clipTail`, `textLength`, with the ellipsis charged against the same budget), and all seven call sites route through it. Budgets are unchanged — 140 / 96 / 160 / 120 / 60, and the 8000-character output tail — only the unit they count.
  - `tests/clipText.test.ts` covers the surrogate-pair boundary, CJK boundaries, an empty ellipsis, `limit == 0` and the tail direction; a `chatStore` regression asserts no lone surrogate survives a long preview. That test is pinned against the old code: restoring the `slice` form fails it.
- **A leftmost pane sat flush against the window edge while its other edges floated（`desktop/src/ui/AppFrame.module.css`）.**
  - The center pane's margin was `8px 8px 8px 2px`, where the 2px left indent only ever meant "the gap above the sidebar". Collapsing the rail zeroes the sidebar column but left that 2px behind, so the conversation sat 2px from the window edge while its right edge floated a full 8px off — the frame read as lopsided, with the left inset too small.
  - The work panel's fullscreen had the mirror-image case: the rail takes the whole frame, but its margin stays `8px 8px 8px 0` — that `0` only ever meant "the center column is to my left" — so the rail kept its top, right and bottom 8px while its left edge sat at 0 on the window border.
  - Whichever surface ends up leftmost now takes the frame's 8px inset in one rule: `.frame[data-sidebar-collapsed] .centerCol, .frame[data-fullscreen] .rightbarCol { margin-left: var(--ds-space-8) }`. Both are animated on the same glide as the grid-template-columns change (`--ds-motion-glide` / `--ds-ease-spring-soft`) and dropped under `prefers-reduced-motion`. The docked-sidebar 2px gap is unchanged.
- **`desktop/e2e/layout.spec.ts` asserted the asymmetry as correct.**
  - The collapse spec required `x <= 4` and `width == viewport - 10`, i.e. it locked in a flush left edge. It now polls once for the settled geometry `8 x (viewport - 16)`, which also stops the assertion from sampling a mid-transition spring value. `git-panel.spec.ts` gains the same once-settled assertion for the fullscreen rail (`8 x 8 x viewport - 16`), which previously pinned nothing about its insets.

## v0.20.2 — 2026-12-08

**The Windows desktop build no longer opens a terminal window for its own
runtime, and the desktop's first launch no longer errors — nor silently picks
a default model.**

### Added

- **`zenagent rpc --no-default-model`（`zenagent/app/runtime_types.py`、`zenagent/cli/rpc/cli.py`）.**
  - The desktop shell spawns its sidecar with this flag: with no `--model`, no saved `default_model` and no profile override, the runtime boots with **no model selected** instead of falling back to the catalog default (`zai-coding-cn/glm-5.3`). Frontends without the flag keep the historical fallback, so CLI / TUI / REPL model-selection behavior is unchanged.
  - "No model selected" is a legal runtime state: boot-time model reads (context guard, thinking default, per-model session id, metrics label, status/`models`/`model` payloads, ACP options) tolerate `None`, and an automation round on a model-less slot restores "nothing selected" afterwards instead of leaving the job's model behind.

### Fixed

- **Sidecar console window on Windows (`desktop/src-tauri/crates/zenagent-desktop-core/src/rpc.rs`).**
  - The release shell is a GUI program with no console of its own and `zen.exe` is built as a console application, so every launch made Windows open a console for it — a Windows Terminal / conhost window titled with the exe path. The `zen rpc` child and the `--version` probe now spawn with `CREATE_NO_WINDOW`: a hidden console rather than `DETACHED_PROCESS`, so the CLIs the runtime spawns inherit it instead of each opening a window of their own.
  - That window hosted the session process itself: closing it terminated the runtime with `STATUS_CONTROL_C_EXIT`, shown as the「会话进程已退出 (-1073741510)」banner. Not a 0.20.1 regression — the spawn had never carried the flag.
- **First launch showed a red `missing API key for glm-5.3` banner（`zenagent/app/runtime_assembly.py`、`desktop/src/state/prefs.ts`、`desktop/src/ui/composer/InputBar.tsx`）.**
  - Root cause: the boot silently claimed the catalog default model, found no key for it, and wrote the miss into `status.last_error`, which the desktop renders as a run failure. With `--no-default-model` the boot reports nothing: `model` is empty, `last_error` stays empty, and the composer chip reads「选择模型 / Choose a model」until a model is picked.
- **Sending with no model (or a cleared key) leaked Python exceptions（`zenagent/providers/registry.py`、`zenagent/providers/stream_options.py`、`zenagent/app/error_notice.py`）.**
  - With no model selected, the registry now returns a stream that raises `NoModelSelectedError` before any request is built, so the run ends through the ordinary terminal-error path and the user's message stays in the transcript.
  - An empty API key used to be sent as `Authorization: Bearer ` and die inside httpx as `Illegal header value b'Bearer '`, classified as a provider outage asking the user to "file an issue". `bearer_auth` now refuses the empty key up front (`MissingApiKeyError`); a caller-supplied `Authorization` in `extra_headers` bypasses the check. Both setup failures classify to headline-only, actionable notices (`notice.error.no_model` / `notice.error.no_key`) with no exception tail.

## v0.20.1 — 2026-12-08

**Desktop conversation charts (`render_chart`), core LLM usage monitoring with a
monthly local ledger and idempotent backfill, and a Settings「使用统计 / Usage」
page powered by an on-demand ECharts wrapper — plus the reusable desktop shell
for downstream products (Rust crate extraction, spawn and brand configuration).**

### Added

- **Desktop-only conversation charts (`zenagent/tools/chart.py`, `desktop/src/ui/chat/ChartCard.tsx`, `chartOption.ts`).**
  - Added the `render_chart` tool: the model passes a flat, semantic JSON spec (bar / line / area / pie / scatter) that is validated with the standard library only — NaN, oversized series, unknown types, cartesian label/data mismatches and multi-series pies are rejected with a fixable error instead of silently repaired — and whose `title`/`summary` double as the TUI/REPL degradation text while the normalized spec reaches the UI model-invisibly through `details`.
  - Gated to the desktop shell by the `zen rpc --desktop-charts` entry-point flag plus `prefs.desktop_charts` (the「对话内图表」toggle in Settings → 对话) with hot skill re-composition; TUI / REPL / headless / ACP never see the tool.
  - Rendered inline in the conversation as a lazily-loaded ECharts card: the `chartOption` mapper maps the spec onto on-demand `echarts/core` modules, paints with the Lumen `--chart-series-1..5` tokens, indexes unlabeled tables, and applies non-finite filtering as a second line of defense.
- **Core LLM usage monitoring hook (`zenagent/usage_hook.py`, `providers/registry.py`).**
  - Every terminal `safe_stream` event (normal `done`/`error` and the `Aborted`/`Exception` fallbacks) now builds one immutable `UsageRecord`; downstream credit accounting plugs in through the exported `UsageSink` / `register_usage_sink` / `usage_scope` / `emit_usage` API (sync or async sinks, idempotent unregistration).
  - Coroutine-level attribution: `usage_scope` merges tags on `contextvars` (inner scopes override `source`/`session_id`, spawned tasks inherit labels), and every built-in call site is tagged — `agent`, `subagent`, `compact`, `title`, `btw`, `goal_verifier`, `llm_hints`, `probe`.
  - Zero-intrusion by contract: sink exceptions, malformed messages and ledger IO failures are isolated to warnings, and all-zero `error`/`aborted` calls are filtered out as retry noise.
- **Monthly JSONL usage ledger with idempotent backfill (`zenagent/usage_ledger.py`, `app/runtime_assembly.py`).**
  - Append-only `~/.zenagent/usage/YYYY-MM.jsonl` shards (`ZENAGENT_USAGE_DIR` override), mounted process-wide for app runtimes only — pure SDK embeddings wire their own sinks.
  - One-shot historical session backfill cut off at the earliest live record (upgrading after days of real conversation never double-counts), serialized process-wide so concurrent first queries cannot double-import, and tolerant of torn or non-object rows.
  - `summarize()` aggregation: overview counters (total, peak day, strict current/longest streaks on local natural days), the 53-week daily activity grid, per-day-per-model detail, and whole-history model summaries.
- **Host-level `usage_stats` RPC (`zenagent/cli/rpc/protocol/_host.py`, `host.py`, `desktop/src/rpc/`).**
  - Answers global ledger statistics with no resident project or session (aggregation runs off-thread), regenerated `wire.gen.ts` wire types, and scripted dev-bridge mock data for the dev browser and e2e.
- **Settings「使用统计 / Usage」page (`desktop/src/ui/pages/UsageSettings.tsx`, `desktop/src/ui/charts/`).**
  - Four blocks: overview cards (compact 万/亿 + K/M/B token formatting), the 53-week Token activity heatmap (每日 / 每周 / 累计 modes, a sparse Sun/Mon/Wed/Fri weekday rail, and a per-cell hover popup with the day's exact token count and calls), a 近7日 / 近30日 smooth multi-model trend chart, and a stacked per-model bar chart (Input / Cache / Output with calls and share in the tooltip).
  - Reusable theme-aware `<EChart />` wrapper on `echarts/core` on-demand imports (Line / Bar / Grid / Tooltip / Legend / Canvas) — Lumen token theming, ResizeObserver resize, safe dispose; the page ships loading, empty, error-retry and manual-refresh states with mirrored zh/en copy.
- **Downstream integration guide (`docs/guide/downstream-apps.md`).** Walks embedding the App SDK (`ZenAppSpec`) and the build-time desktop shell with UI slots.
- **Reusable Rust shell crate `zenagent-desktop-core` (`desktop/src-tauri/crates/`).**
  - Extracted the Tauri shell core into a path-dependency crate (`ShellOptions { sidecar_name }` for the spawned CLI and the `runtime_probe` target, `ZEN_DESKTOP_BIN` override still wins); the app crate is now a thin `generate_context!` wrapper and tray labels derive from the app crate's own `tauri.conf.json` `productName`.
- **`ZenShellConfig.spawn` (`desktop/src/shell/spawn.ts`).**
  - `app` activates a registered `ZenAppSpec` (`--app <id>`) and `args` fully replaces the default flag list (`--mode ask --retries 3 --automations --builtin-browser --desktop-charts`); detached session windows spawn the fallback runtime with the same config.
- **Build-time brand injection `__APP_NAME__` (`desktop/src/brand.ts`).**
  - i18n strings gained a `{app}` placeholder (substituted before `params`, no caller argument needed), and native dialog titles, window titles, and the error boundary now read the injected product name; the tray keeps following `productName`.

## v0.20.0 — 2026-12-07

**Downstream App SDK (`ZenAppSpec`), Named Subagent Profiles, Host/Slot `ext` RPC Namespace, and Build-Time Desktop React Shell with 7 UI Slots.**

### Added

- **Python App SDK & Composable Runtime Assembly (`zenagent/app/app_spec.py`, `agent_profile.py`, `agent/hooks.py`, `project.py`).**
  - Added `ZenAppSpec`, `AppCommandSpec`, `PromptBuildContext`, and opt-in `--app` / `ZENAGENT_APP` / `entry_points` discovery without ever auto-hijacking default `zen`.
  - Supported isolated per-app home and project dot-directories (`configure_app_dirs`, dynamic `zenagent_home`, `config_path`, `mcp.json`, crash logs, REPL history, and protected-path sandboxing).
  - Added composable `system_prompt_builder` (preserving skills, context files, and extension sections), `compose_before_tool_call` responsibility chain (with `PermissionBroker` floor and argument re-validation), app-level `skill_roots` / `skill_filter`, custom slash commands, and `coding_scaffolding_default`.
- **Custom Multi-Protocol Gateways & Dynamic Providers (`zenagent/config.py`, `app/support.py`, `app/runtime_assembly.py`).**
  - Allowed per-model `adapter` overrides in `[providers.custom.<id>]`, keyless gateways (`api_key_env == ""`), `ZenAppSpec.providers`, `ZenAppSpec.stream_fn`, and runtime `upsert_providers` propagation across live and newly spawned RPC slots.
- **Named Subagent Profile Registry (`zenagent/tools/task.py`).**
  - Extended `task` with named `subagent_profiles` sharing the `AgentProfile` schema (`system_prompt_builder`, `tools_allow`, `extra_tools`, `skill_filter`, `model_override`, `thinking_override`, `before_tool_call`) while strictly enforcing parent permission ceilings and banning recursive `task` tools.
- **Host / Slot RPC `ext` & `ext_event` Namespace (`zenagent/cli/rpc/ops_ext.py`, `protocol/`, `desktop/src/rpc/client.ts`).**
  - Added fixed `type: "ext"` request dispatch (`ns` / `op` / `params`) for Host-scoped and Slot-scoped handlers (with standalone `RpcServer` host fallback, loop-safe cross-thread `ext_event` delivery, JSON pre-validation, `on_slot_start` rollback, and `ext_failed` / `ext_invalid_request` / `ext_unknown_op` error codes).
  - Added `RpcClient.ext` and `RpcClient.onExtEvent` in the desktop client with cross-language wire contract tests.
- **Build-Time Desktop React Shell & Slot Registry (`desktop/src/shell/`, `desktop/package.json`).**
  - Exported `@zenagent/desktop/shell` (`ZenShellApp`, `ZenShellConfig`, `ShellProvider`, `useShellConfig`, `useShellSlots`, `useShellRpc`, `useExtEvent`) with 7 UI slots (`startupGate`, `topbarRight`, `sidebarFooter`, `sidebarBody`, `rightbarTabs`, `settingsSections`, `chatInlineRenderer`), brand overrides (`brand.title` / `brand.logo`), and coding feature toggles (`newChatButton`, `automationsNav`, `pluginsNav`, `builtinRightbarTabs`, `builtinSettingsTabs`).

## v0.19.4 — 2026-12-07

**Desktop Built-in Browser for Playwright MCP, session-scoped stdio MCP working directories, and aligned navigation timeouts.**

### Added

- **Built-in Browser for Desktop Playwright MCP (`zenagent/browser/`, `BrowserPanel.tsx`).**
  - Claims default Chromium Playwright MCP servers in desktop sessions (`--builtin-browser` + `prefs.builtin_browser`) by launching headless Chrome lazily on a loopback CDP port (discovering the DevTools endpoint from Chrome stderr or `DevToolsActivePort` with strict port verification and continuous stderr draining) and mirroring the active page into the right-hand **Browser** panel with zero new Python dependencies, zero Rust shell changes, and zero CSP relaxation.
  - Supports human takeover (pointer, scroll, keyboard + IME composition, clipboard paste, JS `alert/confirm/prompt` dialogs) with queued agent tool calls, capture-phase `Esc` release, explicit stop-run cancellation, per-project locked profile with temporary fallback, same-port crash recovery, port-rotation recovery, and automatic fallback to an independent window when headless launch fails.
  - Keeps frames and keystrokes strictly in memory (never persisted to session JSONL, trace, or `ZEN_RPC_LOG`) and leaves TUI/CLI/headless/ACP behavior unchanged.

### Fixed

- **Stdio MCP working directory propagation (`zenagent/mcp/schema.py`, `config.py`, `plugin_wiring.py`).** Stdio MCP servers now inherit each session runtime's `cwd` instead of the `zen rpc` host's initial process directory, so relative output paths and sandbox allowed roots stay aligned with the active project after switching projects.
- **Playwright MCP call timeout alignment (`zenagent/mcp/manager.py`, `browser_wiring.py`).** Added per-server `McpServerConfig.timeout_s` support and set claimed Playwright MCP servers to `65.0s` (above Playwright's 60s default navigation timeout) to eliminate premature 30s transport timeouts on slow-loading pages.
- **Desktop changed-files review bar (`Docks.tsx`).** Show the changed-files review bar only after run completion and allow dismissing it.

## v0.19.3 — 2026-12-07

**Five-surface parity across RPC/GUI, CLI/TUI, REPL, Headless, and ACP, plus a
unified desktop shell.** All five frontends now share OS sandbox controls,
goal hard-budget execution, compaction/retry/subagent observability, and
metrics/rewind/restore history; ACP gains full v1 session lifecycle, slash
commands, elicitation, structured diffs, and `mcpServers`; and the desktop app
unifies its layout with a dual-mode overview panel and clipboard image paste.

### Added

- **Cross-surface architecture & CLI/Headless parity.**
  - Extracted frontend-agnostic `GoalRunner` (`zenagent/app/goal_runner.py`),
    wiring headless `zen --goal` / `--goal-check` (default `max_turns=20` when
    `ZENAGENT_GOAL_MAX_TURNS` is unset) and `zen -p -` stdin prompt piping.
  - Added project-scoped `metrics.jsonl` persistence and read-only query APIs
    (`/metrics`), separated context rewind (`/checkpoints`, RPC `rewind`) from
    workspace file snapshot restore (`/restore`, RPC `restore`), and exposed
    `commands[].args` over RPC.
  - Added `zen projects list/delete`, `zen sessions archive/unarchive/delete`,
    TUI `SessionPicker` archive/archived-view shortcuts (`a`/`v`), and REPL
    `/sessions switch|archive|delete`.
- **ACP v1 deep alignment (`zen acp`).**
  - Added `session/list`, `session/resume`, and `session/fork`, full
    `session/load` transcript replay (thoughts, tool calls/results, images), and
    session-scoped `mcpServers` negotiation (`stdio` + Streamable `http`).
  - Bridged `ask` to `elicitation/create` when `clientCapabilities.elicitation`
    is advertised, emitted ACP `diff` blocks for file edits/writes, reported
    per-turn `usage`, forwarded `subagent_observer` updates, exposed `sandbox`
    in `configOptions`, and enabled shared slash commands, `/skill:<name>`, and
    single-turn `/goal` execution.
- **TUI, REPL & Desktop UI polish.**
  - **TUI**: Added `/review` Git Review modal (`GitReviewScreen`), `sandbox`
    setting & status band segment, `MemoryManager` toggle/source title, and
    worktree branch / Goal budget visibility.
  - **REPL**: Added `/followup` (`chat.follow_up`), `/queue` management,
    `/jobs logs`, live `subagent_observer` updates, `retry_attempt` streaming,
    and unified diff previews before write/edit approvals (`app/diff_preview.py`).
  - **Desktop**: Unified shell layout with a dual-mode overview panel
    (`OverviewSurface.tsx`), clipboard image paste (`pasteImages.ts`),
    `RuntimeDiagnostics` (`runs`, `usage`, `tools`, `metrics`, `rewind`,
    `restore`), `session.retry` wiring, and `commands[].args` completion.
- **CI cold-start smoke verification & UTF-8 stdio.** Added brand-new-machine
  cold-start smoke checks across Linux/macOS/Windows and enforced UTF-8 stdio.

### Fixed

- Resolved 9 cross-surface baseline defects from the five-surface parity audit,
  including `automation_run` read-only permission enforcement, TUI
  `SettingsPanel` memory row, RPC `keep_awake` / `ops_runs` / keyless banner
  clearing, REPL keyless startup & `/model` completion, ACP `session/load`
  modes/config & `loop_detected` handling, and unified `--sandbox` /
  `--allow-outside` propagation across all five surfaces.

## v0.19.2 — 2026-12-06

**Keyless desktop launch, fixed.** Fresh installs (or switching projects when
the default model has no API key yet) now open the desktop app cleanly so the
user can configure keys in Settings and resume immediately without restarting.

### Fixed

- **Desktop sidecar crashed on launch when the default model lacked an API key.**
  `zenagent/cli/rpc/cli.py` and `zenagent/cli/rpc/host.py` now pass
  `allow_missing_key=True` to `prepare()` (matching TUI and ACP), surface a
  non-fatal missing-key hint banner, and clear it automatically as soon as a
  key is saved in Settings (`ops_secrets._reload_key`) or a configured model is
  selected (`ModelManager.switch`).
- **Misleading `protocol_mismatch (server answered undefined)` on early exit.**
  `RpcClient.handshake()` in `desktop/src/rpc/client.ts` now checks
  `frame.type === 'error'` before comparing `protocol_version`, surfacing the
  actual process-exit message instead of a false protocol mismatch.
- **Sidecar smoke verification.** `scripts/build-sidecar.py` now drives a live
  `hello` + `shutdown` handshake against the frozen `zen rpc` binary instead of
  relying on an exit-code-2 missing-key crash.
- **Flaky async queue test in CI.** `tests/test_app_chat.py` replaced fixed
  `asyncio.sleep` calls in `test_submit_streams_and_second_submit_queues` with
  deterministic event/drain waits.

### Architecture diagrams

- Nothing in the graph changes. All 307 Python modules remain at 0 import
  cycles; `RpcServer` WMC tightens further from 544 to 539.

## v0.19.1 — 2026-12-05

**A hardened coding harness, end to end.** Shell tools now run inside an OS
execution sandbox by default on macOS and Linux, long agent runs converge on
their own with semantic loop detection, mid-run compaction, goal hard budgets
and Git-worktree subagent isolation, the desktop turns into a Review-First
workbench with inline approval diffs and a full Git staging/commit loop, and
every remaining backend import cycle (29 modules, 78 edges) is gone.

### Added

- **OS execution sandbox (`zenagent/tools/sandbox.py`), enabled automatically.**
  Pure-stdlib wrappers for macOS Seatbelt (`/usr/bin/sandbox-exec`) and Linux
  bubblewrap (`bwrap`) isolate `bash`, background `jobs` and goal check
  verifiers to the active workspace, block writes outside the workspace and
  protect `~/.ssh`, `~/.aws`, `~/.kube`, `~/.docker/config.json`,
  `~/.git-credentials` and host `.git/hooks` / `.git/config`. Persisted in
  `~/.zenagent/settings.json` (`prefs.sandbox_mode`, default `auto`, overridable
  via `ZENAGENT_SANDBOX`) and configurable in **Settings → Conversation →
  Security & execution sandbox** (`Auto`, `Workspace write`, `Read-only`, `Off`).
- **Harness convergence and isolated subagents.**
  - Semantic loop guard (`zenagent/agent/guard.py`) catches period-2 tool
    oscillations and normalized repeated tool errors.
  - Mid-run turn-boundary compaction (`compact_in_run`) flushes pending
    transcript writes, compacts oversized runs in place with clipped
    tool-result/error excerpts, and resets `guard.last_usage` and `rewind`.
  - Goal loops support optional hard budgets (`max_turns`, `max_tokens`,
    `max_wall_seconds` and `ZENAGENT_GOAL_MAX_*`).
  - `task(worktree=True)` (`zenagent/agent/worktree_iso.py`) runs subagents in
    an isolated Git worktree with write-boundary enforcement and preserves
    committed work on `zenagent/subagent/<label>-<id>`.
- **Desktop Review-First workbench.**
  - Approval cards (`ApprovalPanel`) render inline unified diffs for
    `edit_file` (with balanced removed/added preview budgets and `replace_all`
    tags) and `write_file`, show `cwd` for `bash`, offer a toggleable raw JSON
    view, keep truncation/risk warnings pinned above the action row, and prevent
    `Enter` on focused buttons from approving unexpectedly.
  - Background split panes and non-chat views surface clickable **Needs
    approval** / **Needs answer** badges that focus the pane and switch back to
    chat.
  - The Git panel gains a complete Stage / Unstage / two-click armed Discard /
    Commit write loop backed by `git_stage`, `git_unstage`, `git_discard` and
    `git_commit` RPC ops using `--literal-pathspecs`, `-c core.quotePath=false`,
    `stdin=DEVNULL` and strict repository/symlink containment.
- **Unified desktop CI gate (`scripts/check-desktop.sh`).** Runs all five style
  guards, ESLint (`--max-warnings=0`), Node unit tests, `tsc && vite build`, and
  optional Rust `cargo check` / `cargo test` checks locally and in CI.

### Changed

- **Streaming and diff performance in the desktop renderer.** Incoming
  assistant/thinking deltas coalesce per animation frame (`deltaCoalescer.ts`),
  Markdown rendering and file-reference extraction run in a single pass,
  transcript turns are memoized, folded thinking blocks stay lazy, and
  `gitStore` invalidates diffs per scope with monotonic sequence/generation
  guards (`diffGeneration`, `changesSeq`).
- **Subprocess environment scrubbing.** `command_env()` strips sensitive API
  keys and tokens from spawned shell/verifier subprocesses by default
  (opt-in via `ZENAGENT_PASSTHROUGH_ENV`).
- **Zero backend import cycles.** Split `RuntimeOptions` / structural protocols
  into `zenagent/app/runtime_types.py`, `assemble()` into
  `zenagent/app/runtime_assembly.py`, `CommandResult` into
  `zenagent/app/command_types.py`, and `ToolExecConfig` into
  `zenagent/agent/protocol.py`, eliminating both remaining cycle groups and
  graduating `bootstrap.py::assemble` off the complexity allowlist.

### Fixed

- **Windows `open_external` shell injection surface.** Replaced `cmd /C start`
  in `desktop/src-tauri/src/rpc.rs` with zero-dependency `ShellExecuteW` FFI and
  strict HTTP(S) URL validation.
- **Automation stop race.** `zenagent/cli/rpc/automations.py` now persists the
  terminal run row before clearing `_live` in `finally`.
- **Settings dropdown clipping.** `SettingsPage` `Picker` menus now render in a
  `document.body` portal with `position: fixed` and automatic upward flipping so
  card `overflow: hidden` and viewport bottoms never clip options.

### Architecture diagrams

- **Import cycles drop from 2 groups (29 modules, 78 edges) to 0.** Both the
  27-module `zenagent.app` cycle and `zenagent.agent.loop <-> agent.tool_exec`
  are resolved; `docs/architecture/budget.json` now enforces `"cycles": []`
  across all 307 Python modules and the desktop TypeScript graph.

## v0.19.0 — 2026-12-05

**The desktop is one instrument.** The shell was rebuilt around a single idea:
surfaces are separated by emitted light rather than by borders. Panes float on a
track that owns the climate, buttons became keys with press physics, and the one
ornament — the pixel dial — prints in the climate's own ink. The four named
palettes each bring a light of their own, so choosing one re-lights the app
instead of tinting it.

### Changed

- **The Lumen shell.** The window is a track carrying floating panes; each pane
  is a solid cut out of it, lit along the top edge and glowing underneath, with
  no divider rule anywhere in the frame. The conversation, composer, overlays,
  sidebar, settings, automations and trace all draw from the same materials, and
  `desktop/README.md` now writes the language down.
- **Buttons are keys.** `--ds-shadow-button` has three states — rest, hover
  (the glow spreads, the key lifts a pixel) and press (it sinks into the shade
  on the spring) — so a component picks a state instead of writing a shadow.
  Icon buttons take the same physics with a faint hover halo.
- **One ladder per axis.** Colour is a five-layer stack (static palette → alias
  layer → climate light → derived surfaces → shadows), plus single ladders for
  radius (micro → full), spacing, type (11 … 32 on a unitless leading scale) and
  motion (fast · base · slow · glide · calm). Five guards now run over the
  component stylesheets: raw colour, raw duration, raw radius, a `var()` that
  resolves to nothing, and off-ladder spacing, font size, line height or
  z-index. Each reports the file and line, so a literal cannot quietly re-enter
  the renderer.
- **A palette brings its own light.** `--ds-light` and `--ds-shadow-ink` are
  palette primitives: every bloom, rim, focus halo and cast shadow reads them,
  so VS Code, GitHub and Tokyo Night are lit and shaded in their own temperature
  instead of sitting under the house's amber light and warm brown shadow.
- **The personality of the house palette lives in its light and ink, not its
  paper.** Zen's day canvas is white; the low gold sun and umber ink carry the
  warmth. Layer, menu, sidebar and bubble surfaces follow the white ground, and
  the terminal theme follows the canvas.
- **Overlays fade instead of popping.** The leaving window for popovers and
  inline cards was 120ms against a 200ms exit beat, so a node could unmount
  mid-transition. `PRESENCE_LEAVE_MS` now matches the beat.

### Fixed

- **The night track turned white under two palettes.** `--ds-surface-window`
  mixed the canvas with `--dsw-alias-label-primary-foreground`, which the VS
  Code and GitHub palettes set to white for their buttons: their sidebar sat
  under a 58% white veil after dark. The track deepens toward the shadow ink for
  every palette instead of toward a text colour.
- **A palette that is not the house's own flashed paper on launch.** The boot
  paint in `index.html` was a fixed cream; it now reads the stored palette and
  mode before the first frame.

### Architecture diagrams

- Nothing in the graph changes. The release is the desktop shell, its token
  layer and its tests; no Python module gains or loses a node or an edge.

## v0.18.2 — 2026-12-04

**The desktop installers ship again.** v0.18.1's lazy RPC re-exports are
invisible to PyInstaller's static analysis, so the frozen sidecar was missing
`zenagent.cli.rpc.cli` and all six installer builds failed their smoke test.
The build now collects the rpc package wholesale. The v0.18.1 wheel on PyPI is
unaffected: dynamic imports resolve normally in a real install.

### Fixed

- **The frozen sidecar could not start `zen rpc`.** It died with
  `ModuleNotFoundError: zenagent.cli.rpc.cli` before reaching bootstrap, so
  every desktop bundle built from v0.18.1 lacked a working runtime.
  `scripts/build-sidecar.py` now passes `--collect-submodules zenagent.cli.rpc`,
  and the sidecar's smoke check passes locally again.

### Architecture diagrams

- Nothing in the graph changes. The fix is a PyInstaller collection flag in
  `scripts/build-sidecar.py`, and scripts are not drawn as nodes or edges.

## v0.18.1 — 2026-12-04

**The 0.18.0 architecture review, closed.** The extension surface's import
graph loses two long-standing leaks, one table now drives the error codes both
ends speak, and the architecture gate can no longer be defeated by letting a
file shrink.

### Fixed

- **Clearing the ask queue did nothing.** The desktop ask store's `clear()`
  returned a new state object instead of applying it, so queued questions and
  drafts survived the close. It now resets both.
- **Twelve server error codes rendered English copy in the Chinese UI.** The
  client dictionary predated the automations, git, memory, plugin, runs,
  scheduler, task and terminal codes; each now has zh/en copy, and the locale
  test iterates the server's generated vocabulary instead of a hand-kept list.
- **`mode_failed` was dead on both sides** — the server stopped emitting it and
  the client kept a translation. Removed.

### Changed

- **The tool protocol is imported only from `agent/protocol.py`.** Twenty-five
  modules took `AgentTool`/`ToolResultAgent`/`ToolContext` from `agent.loop`,
  so touching the loop fanned out across the extension surface. Layering tests
  now pin the protocol as the only import target, and that `mcp/` reaches no
  agent module but it.
- **`zenagent.cli.tui` and `zenagent.cli.rpc` re-export lazily (PEP 562).**
  Importing a leaf module — the palette, the wire protocol — no longer pulls in
  the whole Textual app or the RPC server (the palette probe drops from 202 to
  33 loaded modules), and a subprocess test guards each package.
- **One error-code table.** `protocol.ERROR_CODES` is now the single emission
  vocabulary: `scripts/gen_rpc_ts.py` renders it into the generated wire as an
  `ErrorCode` union, and the client dictionary is a
  `Record<ErrorCode, MessageKey>`, so a code without copy fails the build.
  Contract tests watch both sides.
- **The architecture budget's allowlist can no longer keep stale headroom.** An
  entry whose recorded cap sits more than ten lines (or entries) above the
  measured size fails the gate; `--tighten` rewrites stale caps to measured +
  slack and drops dead entries without widening what the gate already accepts.
  `chat.py` (899→883) and `runtime.py` (863→858) were re-recorded, and
  `limits.py` left the allowlist entirely.
- **`scripts/import_graph.py --runtime`** reports import-time dependencies only
  (module-level statements; TYPE_CHECKING and function-local imports excluded)
  and shows zero cycles today, while the default all-nodes view still shows
  the deferred-import cycles it always did.

### Architecture diagrams

- No node or edge is added, removed, or re-drawn in `architecture-full.html`.
  **Changed**: the `protocol` node's claim to be the extension surface's only
  tool-protocol import target is now true — previously twenty-five modules
  reached the same three names through `lp` (`agent/loop.py`) — so the hidden
  static-reference edges from `tools`, `mcp`, `skills` and `exts` re-anchor
  from `lp` to `protocol`. `tui` and `rpc` keep their edges, but their
  package-level re-exports are lazy, so importing a leaf no longer pulls the
  whole front end. The `rpc` node's wire statement (protocol v4) is unchanged.

## v0.18.0 — 2026-12-04

The surfaces another harness needs to drive ZenAgent: a TUI that says when its
composer can take a paste, extensions that load without editing config, and an
ACP session that can be reopened and continued.

### Added

- **`~/.zenagent/extensions/*.py` always loads**, in name order, on every
  frontend (TUI, headless, RPC, ACP) beside the configured `extensions` list.
  A host program can drop one module there instead of rewriting a config the
  user owns; two files naming the same path load once, and the reload note now
  counts the files that actually ran rather than the configured list.
- **A composer-ready marker for TUI hosts**: the Textual composer repaints on a
  cursor blink, so output silence never settles. The TUI now writes
  `OSC 1337;zen-composer-ready` through Textual's writer thread (a raw stdout
  write can split a frame and corrupt an SGR run) on mount and on each turn's
  falling edge. Orca scans it between its alt-screen anchors.
- **ACP `session/load`**: a closed chat reopens, replays its stored transcript as
  `session/update` frames, and continues in the same session; the capability is
  advertised (`loadSession: true`) and an unknown or crafted id answers ACP's
  ResourceNotFound (`-32002`) so a client can start a fresh chat instead.
- **`--resume` accepts a bare session id**, resolved against the session stores
  the same way `session/load` resolves it; a path still wins.

### Changed

- **The ACP session id is now the transcript's own name** rather than a random
  per-process uuid. That is what makes `session/load` work across processes and
  what lets the terminal surface resume the same file. A client that stored the
  old uuid for a session started before this release simply gets ResourceNotFound
  and opens a new chat.

### Fixed

- `load_extensions` ran only when the configured list was non-empty, so a host
  that dropped a file into `~/.zenagent/extensions` saw nothing load.

## v0.17.2 — 2026-12-03

### Changed

- **Project memory is now off unless a project turns it on.** Previously the
  `memory` / `memory_write` tools were registered on every run and the
  `## Project memory` index entered the system prompt whenever the library held
  an entry, so a repository paid for the tools and the prompt budget whether or
  not anyone wanted them. Off means the model cannot read, write, or see that
  the feature exists — no tools, no prompt block.

  A project opts in, highest layer first: `--memory` / `--no-memory` for one
  run, `prefs.memory[project-key]` on this machine (written by the settings UI),
  then `[memory] enabled` in `<root>/.zenagent/config.toml`. That last one is
  the committable layer: unlike `[safety]`, it is allowed in a project file, so
  a repository ships its own answer with its clone.

  Turning memory off never touches the notes. The store is still built, the
  `/memory` panel and the desktop pane still list what is on disk, and `/memory`
  names how many entries are sitting idle and how to enable them. That notice is
  what keeps the four projects that already had a library from going quiet
  without explanation.

### Added

- **A memory switch per project, in Settings → Projects.** That page is now a
  list plus a detail pane: picking a project shows its memory switch, session
  and archive counts, last-used age, and the relocate/delete actions. Enabling
  memory also prints the sentence worth acting on — that tools alone do not make
  a model use them, and a line in the project's own `AGENTS.md` (which already
  reaches the prompt through instruction-file loading) is what does. The TUI's
  settings row teaches the same thing in its description line.
- **`--memory` / `--no-memory`** on every surface, and the `memory_state` /
  `memory_set` RPC ops behind the switch. Both re-reconcile the live agent, so
  the tool list and the prompt follow in the same turn instead of at the next
  boot. Flipping a background project's switch does not reshape the running
  agent.

### Fixed

- **The memory ops kept answering for the wrong project.** `RpcClient.send`
  stamps every routed request with the active project, which silently retargeted
  the per-project switch: the settings page asked for each project in turn and
  every answer was the open project's, so the switch hung on "reading…".
- **A project with no open slot got no answer at all.** The switch is a
  preference, not session state, so the host now answers it directly instead of
  refusing for want of a slot.
- **A manual `/compact` froze the whole desktop for the length of the summary.**
  One `zen rpc` process serves every session over one stdio pipe, and its read
  loop awaited the command, which awaited the summarizer's provider stream: the
  status poll, a transcript read and the click that switches to another session
  all sat unread behind it. A 430k-token transcript takes ~43s to summarize.
  Compaction now runs as a task, so the loop keeps serving; `status.running`
  reports it, a second compact or a prompt is refused with a reason instead of
  queueing, and a session op that would rewrite the live conversation is
  refused rather than appending the old summary into the new file.
- **A compaction could not be cancelled.** It had no abort token of its own, so
  `cancel` only aborted the agent (a no-op for a summarizer) and Esc left the
  request in flight. It now carries its own token: cancel and shutdown stop it
  and write nothing.
- **An exact `/compact` did not run on the first Enter.** The `/` menu treated
  Enter as completion, turning the draft into `/compact ` — visually unchanged,
  so the command looked ignored and people pressed Enter again. An exact,
  no-argument command now runs; prefixes, argument commands and skills still
  complete. A slash command typed while a turn runs is no longer steered to the
  model as literal text either.

## v0.17.1 — 2026-12-02

### Added

- **The editor can pick a model, a thinking level, and a mode.** `zen acp` now
  sends `configOptions` on `session/new` and implements
  `session/set_config_option`: a `model` selector listing every catalog model
  whose key is configured (as `provider/model-id`, because a bare id is
  ambiguous and refused), a `thought_level` selector offering
  off/low/medium/high/max that appears only for a model that can actually
  think, and the plan/ask/auto `mode` selector alongside the legacy `set_mode`
  path. Each change re-sends the full option set and broadcasts
  `config_option_update`, so a model switch that resets thinking cannot leave
  the client believing the old value is still current.

  This is the whole reason a selector was missing: the ACP v1 schema dropped
  `session/new`'s `models: {availableModels, currentModelId}` field, and Zed's
  agent-server layer has no reference to it left — it builds pickers from
  `configOptions` alone, and only from `select`-kind options in the
  `model`/`thought_level`/`mode` categories. An agent that returns only the
  legacy shape (Gemini CLI 0.72 does) therefore shows no model picker at all.

### Fixed

- **A failed turn no longer claims the model refused on content-policy
  grounds.** ACP has no error stop reason, and `refusal` is what clients
  render as "the model believes the prompt violates its content policy" — so
  a 402, a timeout and a 5xx all arrived to the user as that message. The turn
  now ends and the reason ships as ordinary message text, using the actionable
  line `ChatController` already produces ("out of balance: top up, then send
  again") with the raw provider error after `｜` as evidence.

  The reason is read after the run settles, not inside the `agent_end`
  listener: the chat controller writes `last_error` in its own `finally`,
  which runs after that event is emitted, so an earlier read always saw the
  empty pre-run value — and an exception raised inside the listener left the
  turn never settling, hanging the prompt forever. The event now sets its
  latch unconditionally.

## v0.17.0 — 2026-12-02

### Added

- **A fifth surface: editors can drive ZenAgent over the Agent Client Protocol.**
  `zen acp` speaks ACP v1 as JSON-RPC over stdio, so a client such as Zed spawns
  the agent, prompts it, watches streamed text and thinking, sees tool calls as
  cards with absolute paths, answers permission requests, and cancels a turn.
  It assembles its runtime through the same `app/bootstrap.prepare()` every other
  surface uses — one `PreparedFrontend` per ACP session, created lazily on
  `session/new`, so several sessions can live in one process. Prompts are
  serialized per session; a cancel aborts the active turn and settles a queued
  one as `cancelled`. `session/set_mode` switches plan/ask/auto.

  Scope is deliberately the editor contract only: no `session/load`, `list`,
  `resume` or `fork`, no client-provided MCP servers, no `fs/*` or `terminal/*`
  routing, no `elicitation/create`. Those stay on `zen rpc`, which keeps the
  host-level features ACP does not model. Tools keep acting locally inside the
  agent process. stdout carries protocol frames and nothing else — logging,
  bootstrap warnings and tracebacks all go to stderr.

### Changed

- **The permission broker exposes the tool call its confirm callback is asking
  about.** `PermissionBroker.current_tool_call` is set for the duration of the
  callback, because `session/request_permission` must name the same `toolCallId`
  the client already saw in `tool_call`; the callback signature predates that
  need. Deny-all, allow-for-session and the confirm lock behave as before.

- **ZenAgent now describes itself as five surfaces**, not four: TUI, REPL,
  headless, `zen rpc`, and `zen acp`. The README landing page, the frontend
  matrix and the docs index were updated together, and the ACP adapter is held
  to a layering test — `zenagent/acp/` is a stdlib-only edge that may not import
  the app, cli or agent layers.

## v0.16.10 — 2026-12-02

### Added

- **An embedding host can bring its own prompt, its own session file, and ask
  for less scaffolding.** Three new `RuntimeOptions` fields: `system_prompt`
  replaces the coding-agent base prompt outright (`AgentProfile.extra_prompt`
  still appends to it); `session_path` names the transcript file the host
  already tracks — resumed when it exists, created lazily when it does not, and
  never removed by `close()`; `coding_scaffolding=False` drops journal backups,
  the subagent tool and the auto-titler/skill-hint caches. The refcounted job
  manager and LSP clients stay acquired on purpose: the bash/lsp tools create
  them lazily, so skipping the acquire would leave them unreleased.
  `examples/unattended_bot.py` runs a `ChatController` end to end on the three
  knobs.

### Fixed

- **Every project in the desktop rail can now be deleted, and deleting one
  means it.** The sidebar's project header gained a menu (new session / delete
  project), and Settings → Projects lists Delete on every row rather than only
  rows with a manual registration. Delete closes the project's resident
  runtimes, moves its transcripts — archived ones included — into the
  project's `sessions/.trash/`, and drops it from the list; files inside the
  project folder are never touched, and a project with a live run refuses with
  "still running" instead of killing it. Deleting the open project switches to
  the next one first, and a switch that fails aborts the delete rather than
  leaving a shell pointed at a closed slot. This is what kept a leftover test
  project visible: a resident slot still held its unsaved session while both
  surfaces hid their remove button.

### Changed

- **The resident-slot policy is reusable outside the RPC wire.** Capacity, LRU
  eviction, the active slot per project and teardown moved from
  `cli/rpc/host.py` to `zenagent/app/slot_registry.py`; the registry takes a
  slot matching a small `Resident` protocol and a build callback, so the RPC
  host keeps only `prepare`/`RuntimeSlot.adopt`/approval wiring. `RpcHost`
  exposes the registry as `host.slots`; other hosts can supply their own slot
  type instead of copying the host.

## v0.16.9 — 2026-12-02

### Added

- **The desktop sidebar marks every running session, and the OS announces a
  finished one.** Each session row with a live run now carries a green dot —
  the on-screen conversation, a side pane, a background slot whose pane was
  closed, or a run started in a detached window — so the one visible cue is no
  longer the project header's dot, which is gone (an open project was never a
  running session). Every signal the shell already has feeds the mark: the
  agent stream's `agent_start`/`agent_end`, the current session's and each
  live pane's status poll, and the optimistic submit. A prompt this window
  sent stays lit until its reply, which lands only when the whole lane is
  idle — queued follow-ups, goal continuations and auto-compaction included —
  so a burst never looks finished halfway through. When that moment arrives
  while the window is hidden, a system notification names the session and its
  ending; a cancelled or refused prompt never notifies. Notifications are on
  by default and can be switched off in Settings → Conversation; the
  macOS/Windows permission is requested on the first run start (or when the
  toggle is turned on), never from the background.

### Fixed

- **The desktop session row menu is one menu again.** Rename, pin, fork,
  archive and delete all name the row's own path, so a session you are not
  looking at offers exactly what the open one does; the two entries that
  rewrote the conversation on screen (undo last turn, compact context) left
  the menu, and `/undo` / `/compact` in the composer remain the way to reach
  them. Forking another row writes the fork beside its source and keeps the
  view where it was, the way pin and rename already behaved: a row action
  never navigates. Under it, `session fork`, `rename` and `pin` now carry a
  path (a slot-free sidecar write for the latter two), so the desktop is not
  limited to acting on the conversation it holds.

## v0.16.8 — 2026-12-02

### Added

- **A background subagent can be stopped by id — by the agent and by you.**
  The model reaches it with `wait action="kill" job_id="task_2"`, the TUI/REPL
  with `/jobs kill task_2`; both land in the new `TaskManager.kill`:
  cooperative first (`child.abort()`, so the child finishes its turn and
  writes its transcript end line), then a hard cancel after five seconds of
  grace. Killing a finished run is a no-op, not an error. Before this a
  background child had no stop switch at all — only `close()` (every run) or
  the wall-clock watchdog could end one, which is why the timeout had to stay.
- **`wait` on a running child reports what it is doing** instead of only
  `still running after Ns`: elapsed time, turns, tokens, the last tool it
  called, the last text it produced, and its transcript path — read from the
  recorder that already collected them for the tool card. Enough to decide
  between waiting, narrowing the task, and killing it without another round
  trip. `/jobs` likewise lists running tasks beside bash jobs.
- **A cancelled child leaves a terminal record.** The cancellation handler
  writes the transcript end line, the ledger row and an
  `<task-result status="aborted" reason="killed">` envelope, which the
  coroutine's own tail can no longer do once it is cancelled. A background
  run's `status` now mirrors the child's outcome (`aborted`, `truncated`, …)
  instead of always reading `ok` when the coroutine returned.

### Changed

- **`[task].timeout_s` defaults to 0 — a subagent run has no wall-clock
  ceiling.** A clock cannot tell a slow child from a stuck one, and the fuse
  it enforced discarded work that was still progressing: a 900-second audit
  left 30 turns and 7.3M tokens with one line to show for it. A run now ends
  when the model stops, the provider fails, a tool asks to terminate, or the
  parent kills it. The knob stays for unattended setups (the desktop
  parameters page shows the new default), and `truncated` /
  `reason="timeout"` is unchanged when it is set.
- **The background-run registry lives in `zenagent/agent/task_registry.py`.**
  `TaskRun`, `TaskManager`, the process-wide manager, `kill` and the envelope
  format were the registry half of a module that had crossed the 800-line
  architecture cap; `subagents_runtime` re-exports them, so every caller keeps
  its import. The `/jobs` handler moved the same way, to
  `zenagent/app/background_commands.py`, which paid `commands.py` down from
  920 to 901 lines.

## v0.16.7 — 2026-12-01

### Changed

- **The package ships `py.typed`, so downstream hosts type-check against the
  real API instead of `Any`.** Inline annotations are the contract: no stubs,
  no compatibility layer, breaking changes still allowed. Seven modules (the
  shared `types` vocabulary plus `app.{bootstrap,chat,commands,compact,
  runtime,views}`) left the mypy ratchet — 60 remain — so the existing CI gate
  now guards the SDK surface instead of freezing it.

### Fixed

- **Deserialized messages only carry blocks legal for their role.** Assistant
  content keeps text/thinking/toolCall, tool results keep text/image, user
  messages keep text/image; a block illegal for its role is filtered on read
  instead of leaking past the declared union. Malformed input still raises
  `ValueError` under the same contract.
- **The release gate accepts the deliberately empty `py.typed` marker** while
  still failing any other zero-byte wheel entry, and now requires the marker
  to exist at publish time. The artifact assertions live in
  `scripts/check_dist.py`, so the test suite runs the same checks the release
  does, against a real `uv build`.
- **The goal verifier follows a `/model` switch.** It resolves the provider
  stream against the current model on every verification; before, the
  bootstrap adapter stayed pinned, so crossing providers under `/goal` sent
  the wrong wire format until restart.
- **Typing-only fixes with no behavior change**: the full `TranscriptView`
  union on the transcript, the tool-card status literal, a duck-typed
  `JobLike` protocol for the sidebar's job list, an explicit `list[Message]`
  for the summarizer request, and runtime attribute annotations that turn
  optional-slot misuse into a type error.

## v0.16.6 — 2026-12-01

### Changed

- **The desktop's first paint waits on 377 kB of JavaScript instead of 522
  kB.** React and its runtime now build into their own chunk, and the settings
  pages and side panels load when opened instead of riding the boot bundle.
  Nothing about the interaction changed; the window's first frame simply has
  less to parse.
- **The desktop's two oversized modules were split along their real seams.**
  `appStore.ts` was one 1,218-line file that mixed connection, catalogs,
  transcript, turns and session ops; it is now five slices (two of them new
  outright) behind an assembly-only orchestrator. The scripted e2e bridge was
  one 1,036-line switch over every mock answer; it is now domain modules
  (`bridgeChat`, `bridgeSettings`, `bridgeSession`, `bridgeWorkspace`,
  `bridgeGit`, `bridgeProject`) over a shared context, with the Tauri IPC
  surface in its own file. Both were the last desktop entries on the
  architecture gate's allowlist — the TypeScript side of it is now empty, and
  the 800-line cap holds with no exemptions for new code.
- **A `shared/` layer holds what neither `state/` nor `ui/` owns** (lane
  bookkeeping, workspace paths, layout math), and the message catalog is typed
  rather than a string map, so a misspelled key fails the type check instead of
  rendering blank at runtime.
- **Seven floating surfaces dismiss through one hook.** Menus, the command
  palette, the image lightbox, docks and popovers had each grown their own
  outside-click/Escape handling; `useDismiss` now carries the rules, so the
  surfaces agree on what a click-through and an Escape do.
- **The desktop lint gate fails on warnings** and covers the hooks, a11y and
  floating-promise rules, running beside the five style guards
  (tokens/motion/radius/refs/scales). Two source-pin tests moved with the code
  they pin rather than widening their scope.

### Fixed

- **A job-log poll can no longer take the TUI down in a compose window.** The
  one-second poll calls `JobLogScreen.set_view` from `_refresh_status`, and
  guarding on `is_mounted` was not enough: the screen reports mounted before
  `compose()` has added its children, so `query_one("#dialog-body")` raised
  `NoMatches` from inside an event handler. The lookup now yields `None` and
  the poll ends there — `compose()` renders the same snapshot anyway. This is
  the window v0.16.3 closed for `#transcript`; CI hit it on the macOS/py3.14
  leg while the other five legs passed.

## v0.16.5 — 2026-11-30

### Added

- **A subagent's transcript streams into the work panel instead of being
  re-read once a second.** The panel pulled `subagent_transcript` on a
  one-second timer and every poll replayed the child's sidecar from disk, so
  its text arrived in jump cuts — a whole message at a time, up to a second
  late — while the main transcript next to it streamed token by token. Three
  gaps made one symptom: the RPC slot never installed the runtime's
  `subagent_observer`, so the tracker's live buffer stayed empty and the poll
  fell back to the file; the task recorder dropped `message_update`, so a
  child's deltas never left the kernel even when something was watching; and
  the panel had nothing to subscribe to. Opening a panel now subscribes that
  `task` call, and the server pushes one row patch per visible change
  (`reset` / `append` / `replace` / `delta` / `drop` / `end`) addressed by the
  row id the transcript builder already assigns. Prose and reasoning stream at
  token rate, a tool card patches its progress in place, and a settle lands the
  final status immediately rather than on the next tick.
- **The push costs nothing when nobody is watching.** A child is streamed only
  after a client opens its panel (`watch`, released when the panel closes), and
  the slot keeps a bounded watch set, so an unopened `task` run sends no frames
  at all. The snapshot request answers `patch_seq` — the last patch it already
  folded in — so a panel that took its snapshot mid-run drops the buffered
  patches the snapshot contains instead of applying them twice.
- **A slow reconcile stays behind the stream.** Five seconds, not one: it
  repairs an evicted watch or a stalled stream, and it yields whenever a patch
  landed while its page was in flight, so a late page can never roll live text
  back. The poll is redundant now — the stream is the paint path, and the
  reconcile only has to make the panel converge.

## v0.16.4 — 2026-11-30

### Added

- **Computer Use: a builtin MCP server, off until you switch it on.** Vercel's
  `agent-desktop` gives an agent computer use through the OS accessibility tree
  (macOS AX / Windows UI Automation / Linux AT-SPI) instead of screenshots and
  pixel matching: `snapshot` an app into a tree of elements each carrying a
  `ref`, act on a ref, read again to confirm. It ships as a *builtin* server
  rather than a plugin, because it needs no credentials, no bundled skill and no
  install directory — the definition and its pin (`COMPUTE_USE_VERSION`) belong
  to the zen release, and only the switch is yours, in
  `settings.json` → `prefs.builtin_mcp`. Nothing is written to `mcp.json`: a pin
  copied into a user file cannot be moved by an upgrade, which is the one
  property this layer exists to guarantee. Builtins are the lowest merge layer,
  so a definition of your own with the same name still wins, and an untrusted
  project override falls back to the builtin instead of taking it down.
  Enable it in Settings → MCP → Builtin (the card names the pinned
  `agent-desktop` version and the `npx` requirement, and rolls the switch back
  if it cannot connect), or with `zen mcp enable compute-use`. macOS needs the
  Accessibility grant for the app that launches zen; the OS permission, not
  zen's approval prompt, is the real boundary.
- **The 75 upstream tools are folded behind one `desktop` tool.** `agent-desktop`
  publishes 75 MCP tools whose schemas total ~44 KB — six times every builtin
  tool this agent ships, combined — and not one of them declares
  `readOnlyHint`. Hung raw on the model that is a large prompt slice per request
  *and* one approval per click. So `desktop` takes `action=` plus flat arguments
  (upstream names: `ref`/`text`/`app`/`value`/`combo`), dispatches to
  `desktop_<action>`, and only forwards arguments it declares, so a model cannot
  smuggle an unadvertised flag. The tool costs 895 characters of description and
  1501 bytes of schema; `action=help` returns the binary's own version-matched
  guide. `/desktop raw on` exposes the raw set for one session (paying the 44 KB)
  — never persisted — and `/desktop` shows what is on.
- **Read-only actions skip the approval prompt.** A proxy tool can be one
  declaration that both reads and writes, so `AgentTool` now carries
  `read_only_arg` / `read_only_values`: the permission gate downgrades a call to
  read when the named argument holds one of the values. For `desktop` that means
  `snapshot`/`find`/`get`/`is`/`screenshot`/`status`/`permissions`/`list_apps`/
  `list_windows`/`help` work in plan mode and under `--read-only`, while
  `click`/`type`/`press`/`drag`/`launch` stay `write` and stay gated.
- **`zen mcp` grew the builtin switch.** `zen mcp enable|disable compute-use`
  writes the preference and says it takes effect next session (a headless
  process has no runtime to re-assemble); bare `zen mcp` lists the builtin row
  beside the project-trust list.
- **Sessions can be archived.** A session row's menu gains 归档: the transcript
  file stays exactly where it is (an `.archive.json` sidecar next to it holds
  the archived-at stamp), but the row leaves the sidebar, the command palette
  and `zen sessions list`. Settings → Projects grows a per-project 已归档
  section that lists what was put away and restores any of it with one click.
  The model's session tools (`list_sessions` / `search_sessions` /
  `read_session`) still see archived sessions — marked `(archived)` — because
  archiving tidies the sidebar, not the model's memory; `--resume latest`
  skips them.
- **The ask card folds to one status row.** A chevron at the right of the
  status strip collapses the card to icon · title · `1/3` · progress dots ·
  queued count, and the progress dots keep working while folded — clicking one
  unfolds the card onto that question. The folded flag rides the per-request
  draft beside the answers, so a remount or a session snapshot refresh cannot
  pop it back open, and it never carries into the next request; new questions
  arrive expanded. The disclosure is the todo dock's
  `grid-template-rows: 0fr → 1fr` transition, so the two surfaces open at the
  same beat.
- **Four design dimensions get a ladder, and two guards to hold them.** Radius,
  colour and motion had a vocabulary and a guard; spacing, type, leading and
  stacking had neither, which is how the renderer accumulated 1,035 raw spacing
  lengths, 88 raw font sizes and 23 raw z-index values — each one a decision the
  shared sheet could not see. `--ds-space-*`, `--ds-font-10`, `--ds-leading-*`
  and `--ds-z-*` now name every rung in use, and every call site moved onto
  them; the spacing and stacking rungs keep the numbers that were already there,
  so this is a rename rather than a redesign. `pnpm lint:refs` and
  `pnpm lint:scales` run in CI beside the three older guards: the first resolves
  every `var()` against the definition table and discovers runtime-written
  properties by scanning the TypeScript, so its allowlist cannot go stale; the
  second rejects a raw number in a spacing, font-size, line-height or z-index
  declaration, with a baseline for the ten deliberate exceptions.

### Changed

- **The automations surface is a timetable now, not a card grid.** The page was
  a blank canvas with three small cards and no answer to "what is happening,
  what is next, what needs me". It opens on a 24-hour rail that places every
  scheduled round on a real time axis, then a dispatch list grouped by urgency
  (正在运行 / 需要关注 / 接下来 / 已暂停 / 已结束) whose rows carry the next
  slot, a live elapsed clock, the failure reason and one verb, with the rest
  behind a menu; deletion asks inline before it happens. Filters carry counts,
  search covers the prompt and the project, and the empty state is four
  templates that say what each one does.
  The task profile got the same treatment: identity, a three-fact vitals strip
  (next run, last round, permission), the instruction as the main artifact,
  the last round's summary or error, the run history, and the schedule and
  execution settings beside them instead of a single long form. The `已完成`
  filter now means the schedule ended, not "the last round happened to
  succeed".

- **Both automations pages keep their header while the page scrolls.** On the
  board and on a task profile the exit, the title, the row's verbs and Save
  were part of the scrolling content, so editing a long instruction or walking
  the history took away the way out and the task's name. The header is now
  sticky, the descriptive line scrolls away under it to keep the bar compact,
  and a hairline appears only once content is actually sliding underneath
  (a transparent border at rest, so nothing shifts when it turns on). The bar
  stays one row until 640px, then the verbs drop below the title.

- **Every rounded corner now comes from one vocabulary.** The renderer carried
  ten numeric radius rungs two pixels apart (`--ds-radius-4` … `-24`) plus four
  hand-written values (1/3/5/7/9px), so a sidebar row landed on 10, a menu on
  14, the app pane on 14 and the composer on 24: close enough to read as the
  same corner, far enough to read as unfinished — the one the person actually
  named was the input box not matching the surface it floats in. The numeric
  scale is replaced by six named steps — micro 4, small 6, control 8, card 12,
  surface 16, full — and all 286 `border-radius` declarations name one of them;
  the old scale and the dead `--ds-composer-radius: 20px` (which contradicted
  the composer's real 24px) are gone. The composer drops 24 → 16 and the app
  pane rises 14 → 16 so the input and its pane share a corner; sidebar rows
  10 → 8 and cards 14 → 12 restore the three-step nesting gap (row < card <
  surface). Same-role pieces converged while in there — five search fields had
  four shapes, tabs three, and the settings selects and segmented control were
  pills sitting next to 8px inputs. `pnpm lint:radius`, wired into CI beside
  the colour and motion guards, now rejects a raw corner so the ladder cannot
  drift back.
- **Text and the space around it now scale together.** `--ds-font-scale` moved
  font sizes but not the line-heights beside them: sixty declarations carried
  hand-tuned pixel leading — the same 11px label sat on 14px, 15px and 16px rows
  — so raising the setting made the text grow inside boxes that did not. Leading
  is now six unitless factors (`--ds-leading-compact` … `-loose`), the buckets
  the old values already clustered in, and the largest move made to any
  declaration is 0.5px. `--ds-font-10` also lands: 10px was in use two dozen
  times and had no rung, so those labels could not scale at all. The
  `--dsw-radius-*`, `--dsw-shadow-lv*` and `--dsw-font-xs-13`-style aliases the
  port kept beside their replacements are retired for the same reason the
  numeric radius scale went: one concept, one name.
- **Boot no longer waits for MCP: a 12-second launch became a 0.3-second
  one.** `zen rpc` awaited every configured MCP server inside `prepare`, so
  the first `hello` — and with it the window, the sidebar and every request
  behind them — waited on the slowest one. Measured on one machine, to
  `hello`: `--no-mcp` 0.20 s, MCP enabled 1.6–12.6 s, with a single cold
  `npx -y agent-desktop@1.3.1 mcp` at 11.8 s. Connections now run behind the
  bootstrap (`Runtime.begin_mcp_start`), their tools are composed into the
  agent at the next idle point (`apply_mcp_tools`), and a prompt waits a
  bounded grace so the first run never starts on a partial list while a
  wedged server cannot hang it. Boot to `hello` is 0.17–0.30 s; a
  cross-project click, which re-runs `prepare` for the new slot, went 1.31 s
  → 45 ms. One-shot `zen -p` runs still wait: they have no later chance to
  compose tools. `ZEN_RPC_LOG=<file>` now records one line per handled
  request (arrival, duration, which loop, kind/op, never the payload) so a
  boot timeline can be read instead of guessed.

- **`/desktop` joins the slash surface (55 commands).** It reads the builtin
  server's state, switches it on or off, and opens the raw-tool escape hatch;
  `/mcp` gained a line for the builtin row, because a builtin server appears in
  neither `mcp.json` layer and `/mcp` is where a user looks first.
- **The ask card is a transcript row, not a layer over it.** It used to ride
  the floating composer dock: fine while the reader sat at the tail, but once
  they scrolled up looking for context the card kept hanging over the lower
  half of the reading area. It now renders inside the transcript's scroll
  area, so scrolling up scrolls it away and the reader gets the full viewport
  back; at the tail it sits below the last message, pushing the conversation up
  rather than covering it. Card growth (unfolding, a growing multi-select, the
  free-text input appearing, moving to a longer question) re-pins the scroll
  while the view is following the tail, so a card that grows cannot land out of
  sight. Its measured height is published as `--ask-card-height`, which the
  jump pill, the conversation minimap and the chat-width handles subtract on
  top of the composer dock's own reservation, so no floating surface ends up on
  top of the card — and the variable returns to `0px` when a pane stops hosting
  the card, rather than leaving that pane's overlays parked above empty space.
  Split panes host exactly one card, the focused one, because the ask queue is
  global and an untagged request would otherwise render in every pane and be
  answerable twice.
- **The ask card is smaller and denser.** The question went 16px → 14px, option
  rows 9/12px → 7/10px of padding with a 5px gap, section spacing tightened and
  the option list's cap 340px → 200px, which takes roughly a third off the
  card's height. Selection fills, the recommendation pill and the focus rings
  are unchanged: the whitespace got tighter, not the information.
- **A pending question keeps a way back.** With the card inside the scroll
  area, scrolling up hides it entirely, so the jump pill stays up whenever a
  question is waiting — in any scroll mode, not only after leaving the tail —
  and relabels itself for that case. Clicking it returns to the card.

### Fixed

- **A session row was a dead click while a page owned the center column.**
  The automations board and a task profile replace the conversation, but
  `openSession` only changed the selected session behind them: clicking any
  session row (including the one already selected) left the page as it was,
  with no visible answer. Opening a session, starting a new one or forking now
  returns to the conversation from any surface, and the board carries its own
  `返回会话` link.
- **A task profile could open with blank fields when the list was still
  landing.** The one-shot prefill keyed on the route, so a task that arrived a
  tick after the page opened never hydrated — title, prompt and schedule read
  empty while the save button stayed disabled. Hydration is now keyed per task
  id and happens the first time the task is present, without a later push
  refresh overwriting edits in progress.

- **The desktop shell runs with MCP on.** It spawned its child with `--no-mcp`
  from the first shell commit, so `runtime.mcp` was `None` in the GUI: every
  server on the MCP page read "off", every plugin read "ready" but could not be
  reached, and enabling a builtin answered "did not connect". `/mcp test` still
  connected, because that probe owns its own client — which is what made it look
  like the server was broken. The flag is gone; a test pins it, and
  `docs/frontend-matrix.md` records the trap so no future shell re-adds it.
- **A builtin switch that cannot connect says why.** Three distinct causes were
  folded into one `unknown error`: MCP disabled for this process, no manager
  running, and a server that started and failed. Each now gets its own sentence,
  and the write is rolled back so a switch never claims "on" with nothing behind
  it.
- **A request field may not be named `id` or `type`.** The client stamps both on
  every send, so `{"op": "builtin", "id": "compute-use"}` arrived with `id`
  replaced by the correlation id and the handler looked up a server literally
  called `ral1u57`. The builtin switch now uses `name` (the `plugin` field's
  precedent). `protocol.validate_registry()` rejects any request model declaring
  an envelope key, so the next one is caught before it ships.
- **Subagents no longer fail on a gateway that routes by session id.** The
  `task` tool built its child agent without a session id, so every child
  request went out without the `x-opencode-session` header and `opencode-go`
  answered it with a 400 while the conversation itself kept working — any
  subagent through that gateway, even without a model override. Each dispatch
  now resolves the child's own session id from its (possibly overridden) model
  and freezes it alongside the model: a child never borrows the parent's
  session, and an override to another provider gets that provider's policy.
  The `model` parameter description also stops advertising the bare ids the
  strict resolver refuses, which had the agent burning turns on guesses.
- **Twenty `var()` references pointed at tokens that did not exist.** Five names
  were in use and none of them was defined: `--dsw-alias-state-warning-primary`
  for `state-warn-primary` (twelve references, across two settings pages),
  `stroke-subtle` and `stroke-strong` for `border-l2`/`l4`, `label-quaternary`
  for `label-caption`, and a dark-theme menu icon naming a dimmed primary that
  never existed. CSS drops such a declaration silently and moves on to the
  inherited value, so a pending badge had been rendering without its amber tint
  and a settings panel without its border, and nothing in the build said so —
  the colour guard only ever looked at literals. `pnpm lint:refs` fails on the
  next one.

## v0.16.3 — 2026-11-30

### Fixed

- **A deferred status refresh no longer crashes the TUI.** `_on_change`
  coalesces a streaming burst into one `call_later` callback, and that callback
  is not bound to the mount it was queued during: Textual can run it while the
  tree is still composing. `_refresh_status` fetched `#transcript` by id at that
  point, so a missing tree raised `NoMatches` from inside an event handler and
  took the app down. The lookup now yields `None` and the refresh ends there.
  This is the same window 4ac44531 fixed for the job-log screen; the guard was
  the other place that read a widget by id without asking. `v0.16.2` shipped
  without this fix — its tag points at the commit before it.
- **The v1 unit cleanup test asserts what each supervisor actually takes.**
  It expected the unload call to end with the unit's *path* everywhere, but on
  linux the command is `systemctl --user disable --now <stem>` — systemd
  addresses a unit by name and rejects a path. It passed on macOS and had never
  run on linux. Both branches are now pinned explicitly, so the non-host one is
  covered on every host. No product change; the implementation was right.
- **The settings e2e batch types values that are not the defaults.** Two cases
  typed `16384` into `limits.skills.max_index_bytes` as their "changed" value;
  that became the default in v0.16.2, so the edit stopped registering and the
  `保存（2 项改动）` button they click no longer existed. They now type 24576 —
  still in range, still not the default — so they assert two edits and one save
  instead of depending on a number a tuning change may move.

## v0.16.2 — 2026-11-30

### Added

- **The desktop app grows an automations surface of its own.**
  `desktop/src/ui/automations` is new: a page that opens on a live strip of what
  is running right now — elapsed seconds tick locally, so the strip needs no
  push traffic — then a filterable, searchable task list, a task detail page,
  per-task run history with stop and view, and a schedule editor covering all
  six kinds (interval, daily, weekly, monthly, once, cron). Four templates ship
  instructions complete enough to run as-is in both languages; the two that only
  read (`risk-scan`, `deps`) cannot be promoted to writing. A footer switch
  keeps the machine awake so a schedule fires while the app idles, and the
  footer states the timezone the schedules are read in. The sidebar's
  automations row leads the list, replacing the project-less sessions section.
  The backend half of this redo was v0.15.7 — the panel that entry removed was
  the v1 one, not this.
- **Shared skill libraries: `.agents/skills` is discovered.** Skills were read
  from `.zenagent/skills` only, so the cross-harness directory that Codex,
  Cursor, Copilot and Gemini CLI all read had to be symlinked into zen's own
  layout to be seen. Four roots are now searched, highest priority first:
  `<repo>/.zenagent/skills`, `<repo>/.agents/skills`, `~/.zenagent/skills`,
  `~/.agents/skills`. A library copied into both layouts is not an error: an
  identical duplicate is deduplicated silently, and only a *diverged* fork
  warns. Measured on one real machine, the extra roots take the library from 59
  skills to 178.
- **Model-compressed routing hints** (`zenagent/llm_hints.py`). The system
  prompt carries one line per skill, and a SKILL.md description is 200-1000
  characters of prose written for a human. Each line is now a routing hint —
  what the skill is *and when to use it*. Two sources, best-available-wins: a
  deterministic preview (first sentence + the trigger clause, cut at a clause
  boundary, no network) is what always ships, and a cached small-model
  compression (`~/.zenagent/skill-hints.json`, keyed by description content)
  replaces it once it exists. Compression runs in the background and is never
  awaited, so a session start is never blocked and an unreachable provider just
  leaves the preview in place.
- `[limits.skills].description_chars` (default 90) caps one hint; the settings
  page, `zen doctor` and `config.toml` all read the same registry entry.

### Changed

- **The skill index shrinks hints before it drops entries.**
  `[limits.skills].max_index_bytes` default rises 12288 → 16384 (the old figure
  was sized for a 15-skill library; 178 skills at 90-character hints is ~15.2
  KB). Past the cap the hint budget steps down 90 → 70 → 55 → 40 and every
  skill keeps its name; only when even that floor overflows does the list end
  with `... more skills omitted`.
- **The `read_skill` description no longer repeats every skill name.** The names
  are already in the prompt's skills block; duplicating them cost ~2 KB at 115
  skills for no extra information. The description now states the count.
- `SkillRow.source` on the wire gained `shared` and `project-shared`, so the
  settings page can tell a shared library from zen's own.

### Fixed

- **Frontmatter parsing accepts the YAML real skills use.** The reader only
  understood flat `key: value`, so a SKILL.md using a folded/literal block
  scalar (`description: >-`) or nested metadata (`compatibility:`,
  `triggers:`) was rejected and skipped. On one real shared library that was
  66 of 148 directories silently missing. Block scalars are now joined and
  nested mappings/lists are skipped rather than treated as malformed; only a
  genuinely broken file is still reported.
- **Hint compression does not fire from synchronous callers, and a failure is
  not retried forever.** `recompose` is synchronous but runs inside the prompt
  path, so `schedule` can be reached with no event loop; it used to raise
  `RuntimeError: no running event loop` out of the prompt. It now returns 0 and
  claims nothing, so a later async caller still gets its turn. Separately, a
  provider that failed left the cache empty, so every `recompose` — every
  prompt, every reload — re-queued the whole library; failures are now
  remembered per description for the life of the process, and editing a skill's
  description clears the memo for that skill.

## v0.16.1 — 2026-11-29

### Added

- **Sessions open for reading without binding a runtime (view ≠ run).**
  Clicking a session in the sidebar used to send `session resume` first —
  serially waiting out the resume, a global session listing and the transcript
  before anything moved, and spawning a whole new runtime (MCP connections
  included) whenever the session's slot was busy. A click is now a look: the
  highlight and the title switch on the spot, the transcript is the one
  request the click costs (served from the session's file when no slot holds
  it, `resident: false`), and the client owns the current view — periodic
  listings can no longer yank it back. A session joins a runtime slot on its
  first write instead: sending a message, a slash command, a model/mode
  change, fork, rename, pin, compact, undo or a pending-queue action binds
  first (the same `session resume` + saved model/mode/thinking replay), with
  the progress strip saying which session is being prepared; a refused bind
  keeps the draft in the composer; `cancel` never binds. The composer shows
  the person's saved choices while a view has no status to read, the last
  eight visited sessions keep their painted panes for instant back-and-forth
  (revalidated against the file), and per-session row keys stop tool-card
  fold state from crossing sessions. Detached session windows and split panes
  follow the same semantics: focusing is a look, submitting binds.

### Fixed

- **Shutdown lands the transcript before the slow teardown.** `Runtime.close()`
  used to flush the deferred write tail *after* LSP, MCP and background jobs —
  sharing the desktop shell's ~3-second SIGKILL grace with the slowest steps.
  The tail (a write the disk refused mid-run, or a drain still in flight) is
  now joined and written in the first step of `close()`, so an hour-long
  session survives an app kill down to the same in-flight message the kernel's
  per-message persistence already covers.
- **Deleting a session no longer waits on a busy slot that isn't its owner.**
  `session delete` was refused whenever the project's active slot was running,
  and after a delete it reloaded that slot and dropped its queued turns — even
  when the deleted file belonged to some other session (the normal case once
  views don't bind). The busy refusal now applies only to the slot's own
  conversation; trashing another session's file goes through and leaves the
  running turn and its queue untouched.

## v0.16.0 — 2026-11-29

### Added

- **The trajectory view: a chat / trace tab pair on the conversation lane.**
  Every session can now be read as an execution ledger, not just as prose. The
  trace tab carries a three-lane timing overview — model, tool and run spans
  on a millisecond axis with drag-select zoom and pan — above a windowed
  ledger of every recorded event; clicking a row opens the inspector with the
  record's full detail. It is a pure projection by construction: the backend
  only adds three collection points (an `app/clock.py` pair of millisecond
  helpers, first-token time stamped on the model's first delta, and a
  `tool_start` record carrying the tool's wall-clock start), the existing
  transcript records cross the `transcript` RPC as a `trace` side payload, and
  the desktop renders `views + trace` through two pure functions
  (`trace/project.ts` groups turns, `trace/timeline.ts` lays out spans) — no
  view layer holds state that can drift from the ledger. Live sessions stay in
  step (a running turn updates as records land), each session remembers its
  own tab, and both the single-pane and split layouts carry the tabs.
  Degradation is specified, not incidental: sessions recorded before
  milliseconds normalize on magnitude (same-second events may overlap rather
  than crash), turns without first-token time draw the whole span instead of a
  zero-width fake TTFT, tools without a start stamp show in the ledger only,
  and rewritten sessions (undo/retry/compact/fork) degrade to a flat ledger
  instead of mis-grouping.
- **`read_image` cards render what the model saw.** The tool result now
  carries its images across the wire (`result_images` on the view and the
  `tool_execution_end` event, shipped as data URLs), so the desktop's tool
  card previews the picture inline — expand to view, click to zoom in the
  pane-scoped lightbox with wheel zoom, drag pan and double-click reset —
  wherever the file lives. The previous preview re-read the path through the
  workspace-fenced `fs_read` and showed *Could not read* for any screenshot
  outside the project (that is to say: most of them, `/tmp` being the natural
  home of a screenshot). Replayed sessions get the same images through the
  persisted view; the fetch path survives only as a fallback.

### Fixed

- **A session persists each message as it ends, not when the run ends.** A
  crash or kill mid-run used to lose the turn it died in; now every message
  and tool result is on disk the moment it finishes.

## v0.15.8 — 2026-11-28

### Added

- **The agent can look at images: `read_image`.** Every human-facing image
  entry point (`/image`, composer paste, `--image`) already existed, but the
  one an agent actually needs — its own screenshots — had no door: `read_file`
  refuses all binaries, so a Playwright capture was invisible to the very
  model that took it. `read_image` views one image file (png/jpeg/gif/webp, up
  to 5 MB, extension-independent magic-byte sniffing) and returns it as a real
  image block, so a vision model describes what it captured in the same turn.
  It is the twelfth builtin tool and rides the same permission tier as
  `read_file`: an unfenced workspace read, with protected-credential paths
  still confirming. `read_file` now recognizes an image and redirects instead
  of refusing — the refusal names `read_image`, so the model self-corrects
  without losing a round-trip, and a text-only model receives the usual
  placeholder rather than the bytes.
- **Vision flags follow a live probe, not folklore.** `supports_vision` gated
  every image path, and the flags were guesses; the session forensics that
  motivated `read_image` found zero images reaching any model across 107
  session files. Each catalog endpoint was probed with a tiny synthetic image
  through zen's own adapters: `zai-coding-cn/glm-5.3-flash`,
  `opencode-go/claude-haiku-5-5` and `opencode-go/deepseek-v4.1-flash` answer
  and are now flagged true; the two text-only endpoints still reject with
  HTTP 400, where the downgrade path keeps their transcripts honest.
- **The read_image card previews its picture when expanded.** The folded tool
  row stays exactly as it was; opening the body fires one `fs_read` for the
  tool's path and renders the picture above the IN/OUT card — no bytes move
  until the person asks. Clicking the preview opens a zoomable lightbox
  scoped to the chat pane (the sidebar and the work rail keep their space):
  wheel or trackpad-pinch zooms exponentially around the cursor (1–8×,
  clamped so the picture never leaves the pane), dragging pans once zoomed,
  double-click resets, a plain click or Escape closes. The zoom and pan math
  is pure and tested, including the honest special case: an axis whose
  picture has no overflow pins to center rather than opening empty bands.
- **Chat file references to paths that are not there stay plain text.** The
  transcript linkifies workspace paths into the Files panel, and a reference
  to a missing file opened onto a could-not-read note. A new `fs_exists` op
  (a cheap stat through the same sanitized resolve as its sibling fs ops; a
  path outside the workspace refuses with the usual `fs_error`, which the
  client counts as a verdict) feeds an existence store: known-missing
  references render as plain code — no chip, no click — in both inline paths
  and local markdown links, with `file.py:37` checked by its file. Absence of
  a verdict keeps the link, since a failed transport is not evidence of
  absence. Accepted trade, confirmed with the request: a message that
  rendered while its file was missing stays plain even after the file
  appears.

## v0.15.7 — 2026-11-28

### Changed

- **Automations, redone: the scheduler lives in the desktop app's backend.**
  The per-project resident daemon (`zen daemon`, launchd/systemd units) is
  gone: scheduling and execution happen inside the running app's `zen rpc`
  host, so closing the app stops the schedules — by design — and missed slots
  catch up on the next launch. Tasks are machine-level
  (`~/.zenagent/automations/tasks.json` + `runs.jsonl`), one fresh session per
  round (opened from the sidebar, hidden until you speak in it), six schedule
  kinds with one anchor-based due rule (supersede / catch-up / once-expiry),
  two permission tiers (`auto` / `read-only`) with the unattended boundary
  stated verbatim, and `automation_changed` push frames instead of polling.
  `zen automations` keeps the same verbs over the new store; `zen daemon`
  prints a farewell and removes leftover units; v1 definitions migrate once,
  in place. Rust `daemons.rs` from the automations-v1 branch never shipped
  and stays out.

### Removed

- `zenagent/app/automations.py`, `automation_runner.py`, `zenagent/cli/daemon.py`,
  `daemon_service.py` and their v1 tests; the desktop v1 AutomationsPanel and
  its store. `automations.state.json` / `automations.request.json` are no
  longer read or written by anything.

## v0.15.6 — 2026-11-27

### Added

- **New sessions name themselves.** The first user message of a new session now
  goes to one small background provider call (`max_tokens` 128) that summarises
  it into a display name — roughly ten Chinese characters, five or six English
  words — and writes it into the existing `.titles.json` sidecar. Every surface
  already reads a title, so the desktop sidebar and topbar, the TUI picker and
  `zen --list-sessions` all show it with no new plumbing. The call runs off the
  event loop, so it never delays the first token; it is skipped when the session
  already has a stored title, has run before, or holds more than one user
  message; failure is silent and falls back to the first line as before; and it
  is off entirely when a caller injects its own `stream_fn` (tests, SDK
  embeddings), so no second provider call shows up on someone else's bill.
  `/rename` still wins: a hand-picked name is never overwritten.

### Fixed

- **A naming reply that talks first is not taken literally.** "这个会话可以叫：
  抖音日报" and 「名字」。 used to land in the sidebar raw; a short label clause
  in front of the name is now dropped and quote/punctuation wrappers are stripped
  repeatedly, so nested decoration resolves. `Runtime.close()` also waits for an
  in-flight naming call instead of dropping it.
- **The TUI's job-log poll no longer dies on a screen that has not composed
  yet.** The one-second status tick can land between `push_screen` and the
  first compose, where the widgets do not exist; the snapshot is stored either
  way and the screen renders the latest one when it mounts.

## v0.15.5 — 2026-11-26

### Fixed

- **Compaction no longer fails on a gateway that routes by session id.** The
  summarizer is a second caller of the provider, but it built its
  `StreamOptions` from scratch and dropped the session id every normal turn
  carries — so `opencode-go` answered the compaction request with a 400 while
  the conversation itself kept working. It now sends `agent.session_id` the
  way the loop does, and inherits no abort token (`_Run` mints one per run, and
  compaction is not a run).

## v0.15.4 — 2026-11-26

### Fixed

- **A config written by 0.15.2 still boots.** 0.15.3's provider-qualified rule
  refused `default_model = "deepseek-flash"`, so upgrading from 0.15.2 failed at
  startup with `names no provider`. The config file is shared with binaries that
  cannot read a `provider/model-id`, so a bare `default_model` is now migrated
  once on read: resolved to its one catalog match, reported as a warning naming
  the pinned form, and never written back. An ambiguous bare value is still
  refused, and every selection input (`--model`, `/model`, the pickers, task's
  `model`) stays strict. The desktop applies the same rule to a stored bare pref
  from its own catalog before replaying it.

## v0.15.3 — 2026-11-26

### Added

- **Automations.** A per-project resident daemon (`zen daemon`) that starts one
  agent round in a fixed session on a schedule — `daily HH:MM` or `every N<m|h>`
  — and leaves the report in that session. `zen automations add|list|show|rm|
  enable|disable|run` manages the definitions; the desktop's work panel lists
  every project's automations, toggles them, creates them and asks for a run now.
  One daemon per project (none for a project without automations), and the
  control plane is plain files, so the UI needs no connection per daemon:
  `automations.json` is written by the CLI/desktop and re-read by the daemon on
  mtime change, `automations.state.json` is the daemon's single-writer
  bookkeeping, and `automations.request.json` is the "run now" mailbox. A round
  is a `ChatController.submit` into the job's session, so permissions, event
  flow, persistence, aborts and the run ledger behave exactly as an interactive
  turn would; the session's write lease is taken for the round and released in
  `finally`, so the user can open that session at any time. A round that finds
  the session busy is skipped, not queued, and a wall-clock timeout aborts the
  round cooperatively (a watchdog calling `abort()`, never
  `asyncio.wait_for`, which would cancel the run task and wedge the controller).
  Unattended rounds run in `auto` mode: no prompts, but `[tools] deny`,
  catastrophic commands and reads of protected credential paths are still
  refused. `RunRecorder.relabel` lets the runner restate a timeout as
  `failed/timeout` without teaching the shared termination mapping a private
  word.

- **The agent creates automations from the conversation.** The realistic shape
  of the request is a conversation — "watch the daily report, tell me when
  approval drops", then "do that every morning at nine" — so making the user
  leave it to retype the same thing as CLI arguments lost the context the
  conversation had just built. Two tools close that gap: `automations`
  (`list`/`show`, read tier) and `automation_edit` (`create`/`update`/`delete`/
  `run`, write tier, so an interactive session confirms once and a plan-mode or
  unattended session is gated by the tier it already had). Two tools rather than
  one action-switched tool because the approval tier is declared per tool: a
  single tier would either gate `list` or let `create` skip a refusal. No new
  storage or scheduler — the tools are another caller of `AutomationStore` — and
  `run` never executes a round itself: it drops a request in the daemon's
  mailbox, because `automations.state.json` has exactly one writer. With no
  daemon running they say nothing was run instead of pretending. `create` reports
  the unattended permission boundary in the CLI's own words, so a model cannot
  paraphrase it into "you have full permission".

### Fixed

- **Picking a model now carries its provider, so "opencode-go" no longer
  becomes DeepSeek.** Model ids are not unique in the catalog — `deepseek-v4-pro`
  and `glm-5.3` exist both under a vendor and under the opencode-go gateway —
  but every selection path resolved a bare id with "first provider in file order
  wins": the desktop picker sent `model.id`, the TUI pickers sent `entry.id`, and
  `/model`, `--model` and `default_model` all went through `find_model`. Clicking
  the opencode-go row therefore switched the base URL to `api.deepseek.com` and
  the key to `DEEPSEEK_API_KEY`, and the next `task` child inherited that model —
  a subagent that looked like it "defaulted to DeepSeek". Selection now requires
  a `provider/model-id` reference: `resolve_model_ref` refuses a bare id
  outright — even one that happens to be unique today — and names the qualified
  candidates as the hint, so the provider can never be decided by catalog
  contents or file order. The desktop picker and its stored pref, the TUI
  picker/cycle/settings rows and the `/model` value hints all send the qualified
  form; status and model-switch results expose `model_ref` so clients replay it;
  and a successful switch updates `runtime.model`, which is what
  `reload_api_key()` and the settings' "current provider" read. **Breaking:**
  `--model`, `default_model`, `/model` and stored prefs must now carry
  `provider/model-id` (e.g. `default_model = "deepseek/deepseek-flash"`); a bare
  value fails with the exact qualified form in the message, and the desktop
  shows that message instead of silently keeping the old model.

- **A session stops disappearing from the sidebar after you switch away.** Two
  separate causes, both silent. The list was capped at 100 sessions globally
  (`SessionManager.entries` called `list_sessions(limit=100)`) while the
  sidebar pages each project ten rows at a time — so on a 130-session home the
  30 oldest rows, all in one project, simply did not exist, and a session just
  below the cut was visible only while it was current (the placeholder row) and
  vanished the moment you switched away from it. The cap is gone:
  `list_sessions(limit=None)` means every session, and the sidebar's list asks
  for all of them. Separately, a run streaming in a background slot has no
  transcript on disk yet (messages land at `agent_end`), and the listing only
  knew the active slot's own current session, so switching to another session
  or project hid the conversation that was still being written until its turn
  ended. The host now merges every resident slot's live session into the one
  `session list` answer (`entries(live=…)`): a placeholder row that never
  writes to disk and gives way to the real transcript when it lands.

## v0.15.2 — 2026-11-26

### Added

- **Cross-session search.** Three read-only tools let the agent find what an
  earlier conversation settled instead of asking the user to paste it:
  `list_sessions`, `search_sessions` and `read_session`. The search has three
  escalating levels — conversation text, plus tool names and arguments, plus
  tool result bodies — because what a session *did* usually lives in its tool
  arguments: on this machine one query matched 5 sessions in conversation text
  and 16 once tool arguments were included. A miss at one level names the level
  that would match, so the model escalates instead of guessing. No index is
  pre-built: a full scan of 103 sessions / 35 MB measures 56-145 ms. Thinking is
  never searched or returned (dropped in the extractor, once), the tools take no
  filesystem path (the session directory is a `protected` path in the permission
  gate, and `id` is matched as a stem rather than joined onto one), and they
  never write — the listing goes through `SessionIndex(cache=False)`.
  `agent.session.list_sessions` gained `root=` (the project, instead of the
  process cwd) and `cache=` (read-only) for this.

- **A tool-policy rule for history.** The policy block now says to reach for
  `search_sessions` before guessing a path when the user refers to an earlier
  session, and to escalate `include` only when the first level misses.

## v0.15.1 — 2026-11-26

### Changed

- **Reasoning renders as markdown.** The thinking card used to echo the
  model's raw reasoning text, so `**Step 1**`, `- bullets` and fenced code
  showed up as syntax in every frontend. The open body now goes through the
  same renderer as the answer: the desktop reuses `useMarkdown` (sanitized
  GFM, fenced code with its copy affordance, workspace file references wired
  to the rail), the TUI renders a Rich `Markdown` in the expanded row with a
  code theme that follows the active appearance (`palette.is_dark()`), and the
  REPL's live panel renders `Markdown` instead of `Text`. The one-line summary
  drops the markers instead of echoing them, so a collapsed row reads
  `✻ thinking  Step 1: read views.py`. Collapsed rows parse nothing, so
  streaming stays as cheap as before: markdown is only built for a row
  someone opened.

- **One motion token ladder.** The desktop carried three pre-ladder duration
  names (`--ds-transition-duration{,-fast,-slow}`) beside a separate
  `--ds-motion*` pair, so a spinner either borrowed the 200ms interaction beat
  or invented a number of its own. `styles/tokens.css` now has a single ladder:
  interaction beats at 140 / 200 / 320ms, loops at 1100 / 2600ms, and a
  separate 400ms rung for hover intent, which is neither a beat nor a loop. The
  old names stay as aliases pointing into the ladder, so ~40 call sites moved
  without a flag day. `scripts/check-style-motion.mjs` (`pnpm lint:motion`, in
  CI) refuses a raw duration or easing in a project stylesheet, so the ladder
  cannot erode one hand-written value at a time.

### Added

- **Follow-tail scroll ownership.** The transcript now decides for itself
  whether it follows the tail, and the rules live in `state/scrollFollow.ts`
  instead of the view: `following` until the reader scrolls up, `free` after, a
  two-threshold jump pill (`SCROLL_EDGE` 8px to re-attach, `SCROLL_JUMP_THRESHOLD`
  160px to appear — the gap is what keeps it from strobing near the tail), and
  an unseen count of user turns that landed while the reader was away. A
  programmatic scroll (pill, minimap, anchor restore) is flagged for a whole
  smooth flight (`PROGRAMMATIC_FLIGHT_MS`) rather than one frame, content
  growth is told apart from a real upward scroll by comparing two `scrollTop`
  samples, and the seen set is keyed by message id *and* by transcript, so
  neither a shrinking mounted window nor a reused component instance can
  re-count old rows as new. The pill reads `9+` past nine;
  `tests/scrollFollow.test.ts` holds the table and `e2e/follow.spec.ts` the
  round trip.
- **Exit phases for the surfaces that animate.** The command palette, the
  notification popover, the notice banner, the approval card, the context card,
  retry details and the composer docks used to vanish on the commit that closed
  them, because React removes the node in the same commit that would start the
  transition. `ui/presence.ts` keeps "mounted" and "open" apart —
  `closed` / `entering` / `open` / `exiting` — with the leaving window a timer
  rather than `animationend`: `styles/base.css` collapses transitions to 0.01ms
  under `prefers-reduced-motion`, and an event fired on that frame is not
  something a caller can predict. Reduced motion passes `0` and unmounts on the
  next commit instead. An exiting surface is `inert`, not merely `aria-hidden`:
  the node can still hold focus while it fades, and `aria-hidden` over the
  focused element is an accessibility violation. An interrupted exit reverses
  mid-flight instead of jumping back to its first frame. `e2e/motion.spec.ts`
  drives the sequences.

### Fixed

- **A session held by another live runtime says so.** `session_lease_busy` fell
  through to the generic `session_failed` copy — "The session operation failed;
  see the server log" — sending the reader to a log that cannot explain it: the
  server had already named the cause, another `zen` or desktop instance owning
  that session file. It has its own string now ("This session is open in
  another ZenAgent window: close it there and try again"), kept distinct from
  `session_busy` (mid-run in *this* runtime, where cancelling the run is the
  advice), and `tests/locale.test.ts` asserts the lease copy names the lease
  and never mentions a log, in both languages.
- **The wire gate runs inside the project env.** `scripts/check.sh` asked the
  system `python3` for `scripts/gen_rpc_ts.py --check`; since the wire registry
  landed that script imports `zenagent`, which imports `httpx`, and a runner's
  stock interpreter does not have it — every `check` leg died at the wire step,
  including the 0.14.1 and 0.15.0 release runs. It is `uv run python` now, the
  same venv the rest of the gate already synced.
- **The desktop settings e2e follows the retired agent knobs.** Three specs
  still looked up `limits.agent.max_turns` and `task.max_cost`, retired with the
  run ceiling, so the `desktop` CI job failed on element-not-found. They use
  `loop_guard_threshold` and `keep_transcripts`; the guard's description says
  the run ends instead of promising the removed corrective note.

## v0.15.0 — 2026-11-25

### Breaking

- **Coding is the only workspace mode.** The zen and swarm modes are gone:
  their orchestrators (`app/zen/`, `app/swarm/`), the supervisor registry and
  dispatch layer, the `workspace` / `supervisor` / `swarm` / `zen_fleet` RPC
  families, the desktop mode switcher, room/role pages and worker views, the
  `[zen]` / `[swarm]` config tables, and the `swarm_protocol` prompt block are
  all deleted. The wire protocol is **v4**; a v3 client is refused explicitly.
- **`--mode zen` is not a mode.** The permission vocabulary is `plan` / `ask` /
  `auto`; argparse now rejects `zen` with `unknown mode: zen` (exit 2). A
  desktop preference stored as `zen` no longer maps to `auto` — it loads as
  absent and falls back to the app default (`ask`), which is stricter.
- **The architecture diagram dropped the deleted nodes.** `docs/architecture-full.html`
  loses the `app/zen` and `app/swarm` nodes and the five edges that touched them;
  the `cli/rpc` tooltip no longer lists `ops_zen` / `ops_swarm` and the protocol
  line says v4. `docs/arch-gov/*` is a generated snapshot and was not
  regenerated: `brief.md` is annotated as a snapshot of 2026-11-25.
- **Old orchestration data is left on disk and never read.** `[zen]` /
  `[swarm]` tables are accepted, ignored, and warned about once per table;
  `~/.zenagent/agents/`, project `swarm/` rooms and `workspace.json` are
  ignored; old `.zen.json`-marked sessions list as ordinary coding sessions;
  ledger rows with `zen_router` / `zen_worker` / `swarm` kinds stay readable
  and filterable (`RUN_KINDS` marks them historical). Nothing is migrated or
  deleted.

- **No run has a turn or spend ceiling any more.** `[limits.agent].max_turns`,
  `--max-turns`, `AgentConfig.max_turns`, `AgentConfig.max_cost`, `--max-cost`,
  `[task].max_turns`, `[task].max_cost`, `[limits.goal].max_turns` /
  `max_tokens` / `max_wall_minutes`, and the swarm role's `maxTurns` / `maxCost`
  are gone. A run ends when the model stops, the provider fails, a tool asks to
  terminate, output truncation stops resolving, or a repeated batch proves it
  cannot make progress. Watchdogs stay: tool and subagent `timeout_s`.
- **The two loop guards became one interrupt.** A batch identical to the
  previous one, N times in a row (poll-shaped calls exempt), now ends the run
  with `termination="loop_detected"` and a `detail` naming the repeated call.
  Nothing is written into the transcript — the synthetic correctives, their
  `finally` cleanup, and the view-side prefix filter are all deleted. The
  evidence-stall guard is removed outright: its judgement was not provable, and
  an interrupt on a false positive kills a healthy run.
- **A goal stops only on a verdict, a blocker, the user, or an interrupted
  run** (`loop_detected` pauses it, so a resume is one command). The turn
  budget and its wrap-up turn are gone; so are the token and wall-clock budgets.
  `/goal --budget` now reports that it no longer exists.
- **Retired config keys are accepted, ignored, and warned about once** instead
  of failing the load, so a published `config.toml` keeps starting. The limits
  registry and the settings page no longer list them.

### Fixed

- **A guard kill now explains itself on every surface.** `agent_end` carries
  `termination` and `detail`; the `prompt` and `status` results carry `detail`
  too. The one-shot CLI prints it, TUI/REPL leave a transcript notice, the
  session's `run_end` record keeps it, and the desktop usage row names the
  repeated call instead of showing a bare token.
- **A turn that ended with `ok: false` still lands its usage row.** A provider
  failure or a guard kill spent tokens, but the desktop dropped the row before
  reading the termination — the reason was invisible, and the retry row it
  should have settled stayed pending. Both are fixed.

## v0.14.1 — 2026-11-19

### Added

- **Nine more families join the registry; the host gets its own.** secrets,
  limits, skills, plugins, mcp, project, approval and ask are fully declared
  (row shapes for providers, skills, knobs, MCP servers, plugins and their
  live states), leaving `command` — whose result genuinely varies per
  invocation — as the single honest stub. The view trio (status with the
  complete RunStatusWire snapshot under `status`, transcript and its
  subagent variant) is declared too: a `refs()` union type renders the
  transcript row union, and a contract test locks the declared view shapes'
  field names against the handwritten TS mirrors, whose optionality stays a
  frontend refinement for older servers. RpcHost's multiplexed surface gets
  a second registry: hello, project, runs, supervisor and workspace are
  fully declared (RunView, ResidentSlot, SupervisorAgentRow,
  WorkspaceStateWire); swarm, zen_fleet, host-side session/terminal and the
  approval/ask routing carry explicit stub reasons. The declared-but-stubbed
  frontier drops to one kind on the chat surface, six on the host.
- **protocol.py becomes a package.** The registry outgrew the 800-line
  coupling cap because it is 90% declarations; the split (_core machinery,
  _views shapes, _chat chat ops, _host host ops, __init__ assembly with the
  integrity check) keeps every consumer import working unchanged and puts
  every module under the cap honestly instead of growing the allowlist.
  types.ts finishes its migration at 372 lines — re-exports of the
  generated mirrors plus the frontend refinements — down from 854. The
  architecture budget now skips `*.gen.ts`: generated derivatives are
  measured at their source, like every catalog.
- **Nine more ops join the wire registry, and the session family is fully
  declared.** follow_up, steer, prompt (with its images list and
  run-outcome envelope), model, mode, prefs/set_pref, models and commands
  now carry request models the handlers parse through — `ok` correctly
  emits as `boolean` on the three ops whose refusals are normal outcomes.
  All 17 session sub-operations (list through clear_todos) are declared
  with their discriminated request union and per-sub result envelopes in
  the generated types; the handlers keep their inline checks because the
  busy-refusal precedence (a busy session answers `session_busy` before any
  shape complaint) is behavior the registry must not reorder. The frontier
  of declared-but-stubbed kinds drops from 21 to 12.
- **ModelEntry and SessionSummary migrate to the generated types.** Both
  were hand-mirrors of py dataclasses; they are now re-exports of
  wire.gen.ts, keeping types.ts (675 lines) well under the gate cap.
- **The RPC wire contract has a single source of truth.** `zenagent/cli/rpc/
  protocol.py` declares every chat-server op — request fields with types and
  the payload keys each result carries — and `scripts/gen_rpc_ts.py` renders
  those declarations as `desktop/src/rpc/wire.gen.ts` (envelope interfaces,
  request payloads, the memory sub-op union, and the flat event-wire truth).
  A freshness gate (`gen_rpc_ts.py --check`, wired into check.sh) fails when
  the registry changes without a regeneration, so the four-hand-copy drift
  the protocol carried is now mechanically impossible to extend. The
  git/fs/memory/hello/cancel/tools/usage families are declared and their
  handlers parse through the registry's request models (message-for-message
  identical wire behavior; tests/test_rpc_v2.py's 85 cases still pass), and
  types.ts re-exports the migrated shapes instead of hand-mirroring them —
  dropping it under the 800-line cap and paying back its allowlist entry.
  server.py's git family moved to the ops_git.py mixin (the file's split the
  architecture audit planned), taking server.py to 747 lines and paying back
  its allowlist entry too. A frontier test freezes the dispatch surface:
  every kind must be fully declared or carry an explicit PARTIAL stub reason,
  so the registry can only grow honestly.
- **i18n call-site guards.** `t()` falls back to the key itself, so a
  renamed or typo'd message key passed every existing parity test and still
  shipped raw key strings to users. tests/test_i18n.py now walks every
  `t`/`tn` call site in the package (AST-level, `tn` expanded to its
  `.one`/`.other` pair) and fails if a hand-written key misses the catalog;
  desktop/tests/i18nKeys.test.ts pins the GUI the same way (738 literal call
  sites). Both guards carry a surface floor so a silently-broken scan cannot
  pretend to protect anything. scripts/check_i18n.py reports the other
  direction — orphan catalog keys no call site names (TUI 265, GUI 206 at
  introduction) — as a report-only baseline, since dynamic and test-only
  keys make a hard gate lie.



### Changed

- **The desktop e2e monolith is split by flow.** `app.spec.ts` had grown to
  3,317 lines and 104 tests — the highest-churn file in the repo, touched 68
  times — so every feature merged into one shared bottleneck. The tests now
  live in nine per-flow specs (home, composer, work-panel, layout, transcript,
  settings, memory, session, git-panel), each far under the 800-line gate cap,
  with the bridge helpers (`emitEvent`, `setPending`, the platform key consts)
  promoted to `harness.ts` and `PendingItemMock` properly exported from the
  bridge. The `app.spec.ts` allowlist entry is paid back and removed; the full
  suite passes unchanged.

### Added

- **Worktree hygiene joins the gate.** Parallel feature work left merged,
  clean worktrees behind — invisible in review, so they accumulated silently
  (27 retirable at introduction). `scripts/check_worktrees.py` classifies
  every registered worktree (retire / keep-active / keep-dirty / stray /
  locked), and `check.sh` now fails while anything is retirable; `--apply`
  removes those worktrees and `git branch -d`s their merged branches, and
  `--report` lists everything harmlessly. Merged branches holding no worktree
  are reported for a human naming decision, never auto-deleted.

## v0.14.0 — 2026-11-18

**The desktop learns to review.** Review and Worktree are now one Git tab: a
collapsible branch/worktree list, grouped changes with tree and list views, a
lane-drawn commit graph, and per-file / per-commit diffs. A worktree row previews
that checkout read-only — no runtime restart — and the whole rail survives true
fullscreen. The release also carries the Review Rail visual pass and a
transcript-window fix.

### Desktop

- **One Git tab.** The old Review and Worktree surfaces merged into a single
  tab: branches/worktrees above, the working tree's staged, unstaged and
  untracked groups below, then the commit graph. Each section collapses, the
  worktree list is height-capped and sorted newest tip first, and the graph
  page prefetches while scrolling.
- **Preview a worktree without leaving.** Clicking a branch row scopes the
  changes and diff panes to that checkout, read-only; a banner names the preview
  and returns to the current worktree. The old "open/switch" button and its
  runtime-restart path are gone.
- **Tree or list, per surface.** Changes, the commit's file list, and the graph
  each remember their own mode. Trees show folders with recursive counts and
  indentation rails; the same folder path folds independently under staged,
  unstaged and untracked. The commit detail opens its first file and folds the
  rest one at a time.
- **A commit graph that reads like an editor's.** Lane-only SVG rows use
  adaptive lane widths, smooth merge/convergence bends, branch/tag pills (the
  checked-out branch filled), and all local refs — an unmerged local branch is
  visible without fetching. List mode drops the lanes for a scannable history.
- **Fullscreen is the review surface.** The rail spans the window and hides the
  app sidebar; on macOS the header reserves the traffic-light corner. Escape
  exits when idle, and still cancels a running turn first.
- **Review Rail visual pass.** Section rhythm, status dots, shared file-type
  badges, dimmed path prefixes, aligned change counts, `aria-current` rows,
  focus rings and reduced-motion fallbacks. The visual spec and screenshots live
  in `docs/superpowers/specs/2026-11-18-git-review-panel-ui-design.md`.

### Kernel & RPC

- **Git reads off the event loop.** `git_changes`, `git_diff`, `git_log` and
  `git_show` run through the worker thread, so a large diff or history page no
  longer stalls streaming.
- **Worktree-scoped reads.** `git_changes` and `git_diff` accept an optional
  worktree path validated against `git worktree list`; stale or foreign paths
  are refused instead of reading outside the project.
- **History includes every local ref.** `git_log` walks `--branches --tags
  HEAD`, so an unmerged local branch and its tip badge appear in the graph.

### Fixes

- **"Show earlier" mounts one page, not two.** A scroll-into-view and a click
  could both grow the transcript window before React committed; a short cooldown
  keeps one gesture to one growth, and duplicate older-page fetches are
  single-flighted.

## v0.13.14 — 2026-11-18

**The desktop holds more than one conversation at a time.** Up to three sessions
run side by side in split panes — each with its own live transcript and
composer — and any of them pops out into an independent window that shares the
same runtime kernel. Getting there meant requests learned to say which session
they belong to: the RPC host now routes by transcript path, so opening a
session while another is mid-run spawns a sibling slot instead of erroring.
The same release carries a durability pass over the session files themselves.

### Desktop

- **Open sessions side by side.** "Open in split" puts a session into a pane
  strip under the topbar, up to three at once; the on-screen session hides its
  own menu entry and says so with a notice instead of silently doing nothing.
  Every pane streams its own transcript, usage and status against the live
  kernel, with a session-tagged poll that marks a pane dead the moment its
  session stops being resident.
- **Each pane talks on its own.** Unfocused panes carry a slim composer with a
  send button and Esc-to-cancel; the focused pane carries the full dock —
  notice banner and approval panel included — so approval cards always belong
  to the session that asked for them. Panes reserve no phantom dock height:
  no blank band above the bottom edge, focused or not.
- **Pop a session out to its own window.** The pane header's pop-out button
  detaches the session into a Tauri window that boots straight into it, adopts
  the running RPC host and keeps streaming. Detached windows close for real —
  close-to-hide stays scoped to the main window — and a pane dropped at home
  reflects the detach immediately.
- **Closing dissolves cleanly.** Closing a pane returns its registries to the
  primary view and refreshes the transcript; ending a session anywhere tears
  its pane down everywhere. A submit that lands on an evicted session resumes
  it once and retries instead of dead-ending.

### Kernel & RPC

- **Session-tagged routing.** Every session-addressed request carries the
  transcript path it means, and the host serves it from the resident slot
  holding that path — or refuses with `session_invalid` rather than silently
  landing on whatever session happens to be active. Frontend ids are
  per-process salted so two windows sharing one kernel can never collide.
- **A busy holder spawns a sibling.** Starting a new or imported session while
  another is mid-run used to bounce off the kernel's lease refusal; the host
  now spawns a sibling runtime slot and activates it, so the running turn keeps
  streaming untouched. An idle tagged new-session still switches in place, and
  untagged forks keep the kernel's own refusal.

### Session hardening

Four dsh-inspired ideas adopted without giving up the
plain-JSONL transcript: a crash mid tool-run now synthesizes "outcome unknown"
results for the calls it stranded (resume tells the model what happened instead
of silently dropping the calls); large image payloads spill to a
content-addressed `_blobs/` store beside the session file (the line keeps a
SHA-256 ref, loading hydrates it back, missing files degrade to a warning);
task transcripts stamp their delegation depth so a resumed child never resets
to top-level; session listings read a `_index.json` cache validated by size and
mtime instead of parsing every transcript. A failed transcript write no longer
drops messages — the tail is deferred and lands at the next run's end or at
close. And a latent TUI bug is fixed: a tool card whose placeholder was
repainted mid-stream now mounts instead of vanishing from the transcript.

## v0.13.13 — 2026-11-17

**The terminal catches up to the desktop.** `/settings` becomes the desktop page
in the terminal — a full-screen tab strip, two aligned columns, and a dropdown
on Enter instead of a silent cycle — and five inspector surfaces move behind the
same command line: `/secrets`, `/plugins`, `/limits`, `/runs` and `/worktrees`,
plus the goal panel behind the HUD. Alongside them a run now notices when it
keeps re-reading evidence it already has, and the architecture gate stops
charging message catalogs as if they were code.

### TUI

- **`/settings` is the desktop page, not a flat list.** A full-screen tab strip
  (left/right switches instantly, no confirm step), two aligned columns of label
  and live value, and the highlighted row's description above the footer. Values
  are re-read on every render, so a toggle or a sub-picker's result shows
  without reopening; a settings action changes in place.
- **Enter on a value row opens a dropdown.** Every option is visible, the
  current one dot-marked and pre-highlighted; up/down moves, Enter applies and
  repaints the row, Escape cancels untouched. Theme, language, thinking, model,
  search provider and goal pause all use it — the search provider used to be a
  bottom palette that clobbered the page. Key-entry rows keep their pickers
  (the page hides, then resumes); the sidebar stays a toggle.
- **`/secrets` sets, clears and probes provider keys.** One row per provider
  (model catalog and search chain), `s`/`x`/`t` for set, clear and test; probes
  run in-process. The REPL gets the same command as a text listing.
- **`/plugins` toggles and installs.** Installed plugins toggle with Enter, the
  builtin catalog installs, uninstall goes through Confirm; every write
  re-applies the live runtime and defers while a turn streams.
- **`/limits` edits every budget knob.** The desktop page's rows with their
  effective value, CLI-override markers, edit (empty = off) and per-knob reset;
  the adopt contract is shared with the wire so the two cannot drift.
- **`/runs` and `/worktrees` are the first run-ledger views in any frontend.**
  `/runs` lists the project ledger newest-first with status marks, a
  duration/cost column and a field-by-field detail dialog; `/worktrees` is
  read-only and says plainly that switching means restarting with `--cwd`.
- **The goal HUD opens the goal panel.** Objective, status, check, all three
  budgets with what they spent, and the last verdict with its reason;
  pause/resume/clear dispatch the existing `/goal` command, so the panel adds no
  second mutation path.

### Agent loop

- **A run now notices when it keeps re-reading evidence it already has.** The
  tool-loop guard only catches byte-identical calls, so a model that re-asked
  the same question with different flags — the same page through `sed`, the
  same grep, the same URL — could spend a dozen rounds without returning a byte
  the run did not already have, and a checkpoint/rewind re-read paths its own
  report had already summarized. Each run now keeps a coverage ledger of the
  file ranges, search queries and URLs its successful reads returned; two
  consecutive rounds whose every read is already covered inject one advisory
  note naming the repeats. Polls, tests and edits request no evidence, a failed
  or denied call is not recorded, a write/edit clears that file's coverage, and
  `HEAD` or a branch is never treated as immutable. The note is model-facing
  only: never persisted, never rendered as a user turn.

### Governance & tooling

- **The line-count gate no longer charges message dictionaries as if they were
  code.** The 800-line cap exists to stop god classes, but it was counting
  `'key': 'value',` rows as if they carried coupling. `desktop/src/i18n/messages.ts`
  reached 1123 lines and the allowlist was raised five times to keep it (one
  commit called it a "pure data cap exception"; the gate has no such exception,
  it was an allowlist entry, and the allowlist only shrinks). The same trap was
  waiting for `zenagent/i18n/en.py`, which grows ~2.7 lines a day. A file that is
  at least 85% `key: value` lines is now measured in **entries** against
  `CATALOG_CAP = 800`; six files qualify, while the eight real god classes
  (`limits.py` 953, `appStore.ts` 1195, `app.spec.ts` 2749 …) are still counted
  in lines.
- **The 85% ratio is the structural guard, not a floor picked by feel.** Above
  it, a catalog's code lines stay under 18% of its length, so moving logic into
  the dictionary drops the file out of catalog territory, back under the line
  cap, and fails. Pinned by `test_logic_in_a_catalog_does_not_escape_the_line_cap`.
- **Two debts in the allowlist ledger paid.** Three real paths had drifted to
  the allowlist's top level, where the gate never read them — a cap nobody
  enforces reads like a cap that is holding, so stray top-level keys are now a
  violation rather than a shrug. And `67635a0` had raised all five python entries
  to `1000` (real: 875–953) while adding an unrelated swarm gate, so the notes'
  promised "+10 headroom" was really +47 to +129; re-baselined to real+10.
- **The desktop catalog is pinned on placeholders, not just keys.**
  `translate()` leaves an unknown `{name}` on screen verbatim, so a Chinese
  string that renames a placeholder ships a literal brace to a user. The TUI
  catalog has been checked for this since `d287087`; the desktop one was not.
  All 749 keys currently agree, so this is a ratchet, not a repair.
- **Two entries re-baselined for the TUI work.** `commands.py` grew to 910 with
  the panel commands and is recorded at 920; `cli/tui/app.py` reached 812 with
  the new surface launchers and joins the ledger at 822. Both are on the same
  2026-12-31 payback plan.
- `i18n/en.py` now has 213 keys of room instead of a projected deadline, and
  `docs/guide/i18n.md` records why the two catalogs are shaped differently —
  TUI one file per locale (the gettext `.po` shape), desktop one file per feature
  surface (the Rails/i18next shape) — and why re-splitting the desktop one by
  language would cost a dimension without saving a line.

### Fixed

- **A REPL command typed mid-stream no longer ends the session.** `/mcp` retry
  and `/shake` rewrite state that refuses mid-run and were not in the deferred
  set, so typing one during a live turn raised out of the REPL and ended the
  session. Both now wait for the turn to settle like `/compact` and `/reload`.

## v0.13.12 — 2026-11-17

**A screenshot now reaches the model that asked for it.** Tool results from MCP
servers and other tools carry images, but the OpenAI and Google adapters dropped
them — the model got a file name and no pixels — and an oversized result could
kill the MCP read loop outright. Every connected wire format now carries tool
images, a text-only model is told that an image was dropped, and the stdio
transport reads large results. A config typo also names the field and the way
out.

### Fixed

- **A config field this build does not know now says so.** An unknown table or key
  under `[limits]`, `[task]`, `[zen]`, `[swarm]`, `[tools]` or the provider
  tables is still refused (a typo must fail loudly), but the message now names
  the exact field, the running zen version and the two ways out — upgrade zen, or
  remove the field — so a user can fix it without reading the source, or quote
  the message in a usable issue.
- **Tool images now reach every vision model.** Each adapter carries a tool
  result's images its own way: OpenAI chat-completions follows the tool messages
  with one user turn, Responses puts them in `function_call_output`, Gemini 3+
  nests them in `functionResponse.parts` (older Gemini gets a separate user
  turn), and Anthropic keeps successful results inline while moving an error
  result's images after the tool results.
- **A text-only model is told when an image was dropped.** Images in user or
  tool messages become explicit placeholders instead of disappearing, and an
  empty or whitespace-only tool result says `(no tool output)` (an image-only
  one says `(see attached image)`), so strict endpoints no longer receive an
  empty tool message.

- **An MCP server's large tool result no longer kills its read loop.** The stdio
  transport used asyncio's 64 KiB line limit, which a normal screenshot's base64
  payload exceeds; the reader died and every in-flight call waited out its
  timeout. The limit now covers image-bearing results (32 MiB).

## v0.13.11 — 2026-11-17

**A session can now work toward a goal on its own.** `/goal` sets a verifiable
objective; an independent check decides when it is met, and the next turn starts
by itself until the goal completes, blocks, or hits a budget that can be
switched off entirely with `0`. Two session-list fixes landed alongside it: the
conversation being written stays visible in the sidebar, and a brand-new one is
listed while it is still materializing.

### Goal loop

- **`/goal` keeps one session working toward a verifiable objective.** After each
  clean turn an independent verifier decides whether the goal is met; if not and
  the budget allows, the next turn starts automatically. `/goal pause`, `/goal
  resume` and `/goal clear` control the lifecycle.
- **Two verification paths.** A user-supplied `--check "<command>"` is the
  authoritative check (exit 0 = met, bounded output, hard timeout); goals without
  a check use an independent one-shot model verifier over a bounded transcript.
- **Hard budgets and named stops.** `[limits.goal]` sets turn, wall-clock and
  token budgets; token/wall overruns abort the live run, the turn limit gets one
  wrap-up turn. No-progress, repeated identical check failures and repeated
  verifier errors become `blocked`; the goal record survives resume/compaction.
- **Budgets can be switched off.** `[limits.goal]` `max_turns`, `max_wall_minutes` and
  `max_tokens` accept `0` = no ceiling (Settings → 参数与预算 writes the same file),
  and `/goal --budget 0` drops the turn cap. The check timeout and verifier output
  stay bounded on purpose: they guard a subprocess and one model call.
- **TUI and desktop surfaces.** A goal HUD/sidebar section in the TUI and a goal
  chip/panel above the desktop composer show status, budget and last verdict.
  Settings can pause the goal when leaving a session; the default keeps it active
  so switching back resumes. Persisted `--check` goals restore paused after a
  restart/import until `/goal resume` confirms the command.

### Fixed

- **A session in the middle of a turn stays in the session list.** The transcript
  is written at `agent_end`, so a live session had no message lines yet and the
  listing hid it as a header-only leftover — the sidebar lost the conversation
  for the whole turn, which a goal turn can stretch to minutes. A file that
  recorded activity is now kept, and a running goal session takes its title from
  the goal's objective until the first turn names it.
- **A new conversation is listed before its first message.** The current session,
  still lazy on disk, gets a placeholder row ("New session") so it can be found
  and re-selected; the row is replaced when the real transcript lands.
- **The Limits page explains the goal knobs.** The five `[limits.goal]` rows and
  their group had no copy in either locale, so the page rendered raw i18n keys.

## v0.13.10 — 2026-11-16

**The Windows desktop build compiles again, and CI now proves it.** 0.13.9 fixed
the sidecar freeze, so both Windows legs got as far as the Rust build — and hit
a second, older break: `open_external` (2026-11-14) called
`Command::creation_flags` without importing Windows' `CommandExt`, and nothing
in the pipeline compiled a `#[cfg(windows)]` block. The desktop release was the
only Windows compiler, hours away from a developer's edit.

### Fixed

- **`open_external` imports `std::os::windows::process::CommandExt`.** Windows
  bundles build again; macOS/Linux paths are untouched.
- **A `desktop-rust-windows` CI job (windows-latest) compiles the crate** with
  `cargo check --tests`, so platform-gated Rust cannot rot unseen between
  releases. Cross-checking from macOS is not an option — `ring`'s C needs the
  Windows SDK headers.
- **`tests/test_platform_imports.py` fails on a module-level import of a
  POSIX-only stdlib module** (`fcntl`, `termios`, `pwd`, `msvcrt`-only peers).
  That is exactly the 0.13.8 sidecar crash; the guard reproduces it on the
  pre-fix tree, so the next one fails locally instead of in a frozen build.
- **Two REPL tests no longer race the end of a run.** `/compact` and `/reload`
  refuse mid-run by design, and both tests typed them before the turn settled —
  the failure mode `ci` hit on `main` (ubuntu/py3.14 and macos/py3.13). They now
  hand the REPL a no-op line until the run's status line proves it is idle, and
  the compact test stops reading the developer's MCP configuration (`mcp=False`).

## v0.13.9 — 2026-11-16

**The Windows desktop build no longer dies on import.** 0.13.8's swarm room
lock imported `fcntl` unconditionally, so the frozen Windows sidecar crashed
with `ModuleNotFoundError: No module named 'fcntl'` before its bootstrap. The
desktop release failed on both Windows legs (macOS and Linux built fine), and
`zen rpc` on a Windows source install hit the same import.

### Fixed

- **The room's one-writer lock is platform-neutral.** `room_file_lock` keeps
  `flock` on POSIX and uses a one-byte `msvcrt` lock on Windows; a platform
  with neither primitive still refuses the room (`SwarmLocked`) instead of
  running it unlocked. A subprocess test hides `fcntl` and imports the whole
  `zen rpc` chain, so the Windows-startup regression cannot return silently.
- 0.13.8's release prep is otherwise unchanged: the same pi learnings, the
  same durable rewind / compaction / follow-up work.

## v0.13.8 — 2026-11-16

**Five pi learnings landed, and the review pass made each hold end to end.**
A rewind now survives a restart, compaction keeps a recent tail without
orphaning a tool result, the model can be extended at its stop instead of
starting a new run, extensions contribute named prompt sections, and an idle
launch writes no transcript. Reviewing that work found the durable branch
record was writing positions the file had not received yet; fixing it
re-shaped the persistence seam and the pending lanes.

### Added

- **A rewind survives the process.** The session kernel gains a structural
  `window` selector (a record + the replay so far → a projected buffer) and the
  app owns the `branch` vocabulary: the record skips the abandoned span, the
  report follows it, and the span stays in the file as the audit trail. Corrupt
  or out-of-range records are ignored rather than losing the transcript.
- **The follow-up channel is consumed by both frontends.** `Agent.follow_up()`
  queues text the loop injects only when the run would otherwise stop (abort,
  error, cost and `max_turns` stops leave it alone). The TUI's `ctrl+q` now
  extends the running turn instead of parking the next run; the desktop sends
  the new `follow_up` frame on `Ctrl/Cmd+Enter` or the labelled 接续 button, and
  both surfaces report `status.continuing`.
- **Named extension prompt sections.** `add_system_prompt(text, section=...)`
  renders one provenance block per section (`extension.<name>`, `cache_class
  session`), re-registering a section replaces it in place, and a second file
  claiming the name keeps the first with a warning.
- **Pending lanes render row by row.** Every queued or steering message is its
  own row with its own actions (升为插话 / 立即插话 / 取回); the group keeps a
  header and 清空全部. The continuation dock gains its own cancel.
- **立即插话 (send now).** `session op=interrupt_pending` aborts the live turn
  and sends that row as the next ordinary user turn. The abort is idempotent
  and preemptive — one abort per live turn, never per message — and steering
  that had not reached the model is demoted to the strict-FIFO queue lane.
- **Re-compaction merges instead of rebuilding.** `compose_compact(
  previous_summary=...)` renders the new `compact.update` block when the
  transcript already leads with a summary.

### Reliability

- **The durable rewind actually addressed the file.** The persist subscriber
  writes a run's messages at `agent_end`, so a branch written mid-run pointed
  past the end of the file and its range check discarded it. The controller now
  tracks the run's messages and flushes them before the record; resume then
  equals the live view and the report keeps its place.
- **Rewind projects in transcript space.** `transform_context` receives
  `[system, *messages]` while rewind positions come from the transcript; the
  prefix is stripped for the projection and restored afterwards (the off-by-one
  that shifted every boundary is gone). The checkpoint round's tool results
  stay in the kept head, one report object serves the request and the file, and
  a single orphan rule serves both the branch window and the rewind.
- **A manual `/compact` shrinks the conversation.** It keeps a quarter of the
  transcript (still capped at pi's 20k) instead of keeping any conversation
  under 20k verbatim and summarizing one message; auto-compaction is unchanged.
- **A takeover burst cannot lose its abort.** `submit` marks the controller
  busy before scheduling, takeovers serialize, and a takeover yields once so
  the next abort has a live run to cancel — without it the second interrupt was
  a silent no-op and the texts ran in FIFO order.
- **A failing disk never kills a rewind request** (the persist subscriber's
  discipline); persistence is attempted once.

### Fixed

- `status` carries `continuing` as a flat key (the desktop reads flat keys, so
  the dock could never appear), `session op=dequeue` accepts `pending_id` for
  one named row in either lane, and taking a steering row back also drops its
  queued text from the agent.
- The 0.13.7 release prep left `zenagent/__init__.py` at 0.13.6 while
  `pyproject.toml` said 0.13.7 (which `scripts/release-check.sh` rejects);
  both are now 0.13.8.

### Governance & tooling

- The desktop dev bridge mirrors the new frames, a Playwright spec (six
  scenarios) pins the follow-up / take-back / send-now controls, and the LOC
  allowlist registers `session.py`, `appStore.ts` and `bridge.ts` with payback
  notes.
- The plan for this work records the persistence-timing correction that the
  first implementation missed.

## v0.13.7 — 2026-11-14

**A full architecture audit's findings are closed, and Runtime stops being a
god class.** The 37-finding audit (3 P0 / 10 P1 / 24 P2) ran through a
34-task cleanup plan plus a fresh reviewer pass, then the audit's remaining
Runtime split lines landed. The kernel's behavior contract is unchanged; what
changed is where things live and which holes are closed.

### Security

- **Search tools join the credential gate.** `grep`/`glob` read their whole
  `path` root, so a `grep` over `~/.ssh` read every key it contains — the
  audited read-then-`fetch` exfiltration chain still ran in auto mode. Both
  now confirm like `read_file`, in every mode.
- **The project-MCP trust gate survives a plugin reload.** `reconfigure`
  used to call `load_mcp_config` without the withhold step — "reload
  plugins" in a hostile repo silently spawned the stdio command bootstrap
  had withheld. One shared loader gates attach and reconfigure.

### Reliability

- **One JSONL discipline everywhere.** `agent/jsonl.py` owns fsynced appends
  plus torn-tail repair for sessions, the run ledger, swarm rooms and work
  items (work-items load previously destroyed the first record after a
  crash); appends probe the last byte instead of re-reading whole files.
- **Swarm rooms refuse a second process.** The room lock is real
  (`SwarmLocked` → a friendly refusal), a failed start releases the flock
  instead of deadlocking later requests, and roster/manifest writes are
  atomic.
- **Transcript write failures surface.** A failed session append counts,
  warns once and notifies the UI instead of a silent stderr line.
- **The fleet delivers its last reports.** A paused report pump re-drives
  itself with exponential backoff (2 s…60 s) instead of stranding the final
  worker reports forever; `close()` awaits worker tasks.
- **Session leases degrade loudly** (and Windows lock conflicts report
  busy instead of silently unlocking); the `app` package lazy-loads, so
  importing it has no import-order landmines.

### Structure

- `Runtime` went from 879 to 514 body lines / 638 file lines: skill
  recomposition lives in `app/skills_recompose.py`, the limits knobs in
  `app/limits_apply.py`, the 245-line assembly in `bootstrap.assemble()`
  (with its rollback), and the plugin lifecycle in `plugin_wiring`.
- `repl.py` (1027 → 786), `ops_config.py` (969 → 294, split into
  `ops_secrets`/`ops_skills`) and `modals.py` (1042 → 49, split into
  dialogs/palette pickers/approvals/editors) all left the god-file list.
- The approval wire event carries `argsTruncated`; desktop renders a
  truncation marker.

### Governance & tooling

- `scripts/check.sh` gains a **mypy ratchet** (77 modules frozen; new
  modules must be clean) and the LOC allowlist dropped ten entries after
  the splits. Governance manifest v8: `gov_diff` CLEAN, `gov_health` PASS.
- Tests are hermetic (scripted REPL runs no longer load the developer's
  real `mcp.json`), pytest-timeout guards the gate, and CI covers 3.13.

## v0.13.6 — 2026-11-13

**Zen workers now run on the router's model and can ask a human.** A worker used
to fall back to the configured default model — so a router switched with `/model`
spawned workers on a different brain — and carried no cost cap. Workers now
inherit the router's model and thinking, take `[task]` budgets, and get the
slot's ask channel; `auto` still downgrades to `ask`, but no longer lands in a
tool call that can neither run nor ask. Swarm run units now assemble through
`prepare()`, the same path as every frontend.

**The no-confirmation permission mode is now `auto` (formerly `zen`).** The
old name collided with the Zen workspace mode in every conversation about
"zen": a workspace mode, a router fleet and the autonomy rung all shared one
word. The permission mode is now `plan` / `ask` / `auto`; the Zen workspace,
its fleet and `workspace.json` are untouched.

**The swarm composer closes the gap with coding and zen where the room can
support it.** The plate was already shared; the remaining differences were the
room's missing stop control, a command menu with no help or role picker, no
model/mode visibility, and no way to put a workspace file into a task.

### Added

- **The empty room plate is a stop control** — while tasks are running or
  queued, an empty composer turns the primary button into stop (and Esc does
  the same) instead of leaving `/stop` as the only way out. The button is send
  again as soon as there is a draft.
- **`/help` is a real command table** — it lists the room commands with their
  meanings and the `@` rule, instead of just reopening the slash menu.
- **`/reset` asks which role** — a bare `/reset` opens a role picker; an
  explicit `/reset <role>` still works, and an unknown role keeps the inline
  error.
- **Target model/mode/thinking are visible** — selecting `@role` shows
  `model · mode · thinking` in the preview and in the mention menu, so a room
  post says how the chosen role will run without overriding its manifest.
- **The room composer switches the whole room's model** — the model chip is
  enabled without an `@` mention and writes `model` back to **every role** in
  the room, one role at a time. That includes roles reached by an agent's
  reply (`@A` → `@B`), which previously could hit a different or unbound
  provider. "Role default" clears the override. Running tasks keep the model
  they started with; later tasks use the new one.
- **`@` also finds workspace files** — with a query, the room's mention menu
  lists matching files and directories after roles. Files are inserted as
  `@"path"`, which the room's role parser cannot mistake for a role; a file
  path is context for the task, not a delegation by itself.
- **A session belongs to one workspace mode** — project session summaries
  carry `workspace` (`coding` / `zen`, derived from `.zen.json`), and the
  coding sidebar lists only coding sessions; Zen's roster lists only its
  router/workers. Sessions without the field (older files) count as coding.
- **Zen workers get readable names and a real conversation view** — the roster
  title is the user title, else the focus, else a one-line summary of the
  worker's first task; clicking a worker opens its read-only transcript in the
  center column with the same message/thinking/tool/diff renderers as coding
  and subagents, instead of the old drawer.
- **Configured swarm roles always render** — the sidebar is sourced from the
  project role files, not from live runtime instances, so a room with three
  roles shows three agents (idle) before any run starts.

### Changed

- **The archived global room no longer warns on every room open** — the
  per-project room starts silently; the old `~/.zenagent/swarm/` is still not
  imported.
- **The permission mode formerly called `zen` is now `auto`** — `--mode auto`,
  `/mode auto`, worker `mode = "auto"` and role manifests all use the new
  name. `--yes` maps to `auto`. The old spelling is still accepted at the
  edges (CLI flag, `[zen] worker_mode`, role manifests and saved desktop
  prefs) and normalizes immediately, so existing configs and roles keep
  working; the workspace mode named Zen is a separate concept and did not
  change. The prompt block is now `auto_mode`.
- **The room command menu and the mention menu stay one composer flow** —
  `/reset` opens its picker from both the menu and Enter; `@` keeps roles first
  and adds files only when the query narrows them. `/help` and `/reset` return
  to the same quote/attachment state, and stopping never clears a draft.

## v0.13.5 — 2026-11-13

**coding, zen and swarm now sit on one control plane.** They still schedule
differently, but a project has one live-agent registry, one workspace mode, one
run ledger, one approval router and one dispatch entry point underneath them.
A session also has one writer: a second runtime is refused instead of racing
the first.

**Retries no longer cost streaming, and the desktop turns them on.** v0.13.4
learned to classify connect failures as transient, but nothing retried them:
`--retries` defaulted to 0 and the desktop child never received the flag, so a
few seconds of packet loss still ended a run with "Cannot reach the model
provider".

### Added

- **A project control plane** — `AgentProfile` now carries role-side assembly
  (identity, tool policy, plugins, skills, MCP, session ownership) instead of a
  pile of role flags on `Runtime`. `Supervisor` is the per-project live-agent
  registry: RPC slots, zen workers and swarm `(role, work item)` runtimes
  register with it, and `supervisor op=status` returns the workspace mode, live
  agents, running count and pending approvals. `dispatch` / `approve` / `cancel`
  are the typed entry points on top of the same registry.
- **Backend workspace mode** — `workspace op=get/set` persists
  `coding|zen|swarm` under the project's state directory, with the Zen router
  session alongside it. Desktop boot, project switches and mode switches read
  the backend value; `localStorage` is only an offline cache. The value records
  the desired mode, not the lifecycle: fleet/room start and stop stay with
  their orchestrators.
- **A project run ledger** — `~/.zenagent/projects/<key>/runs.jsonl` records
  every top-level agent run with a stable `runId`: kind (`coding` /
  `zen_router` / `zen_worker` / `swarm` / `subagent`), agent, session, work
  item, parent run, status, termination, turns and cost. `runs op=list/get`
  queries it over RPC across modes. The ledger is best-effort and append-only;
  it is a projection for a cross-mode timeline, not a replacement for the swarm
  task table or the zen roster.
- **Crash recovery and subagent rows in the run ledger** — when a runtime
  attaches it first closes stale `running` rows: its own session is safe to
  close because it holds the writer lease, and other sessions are probed once
  per process. Subagent dispatches append `kind=subagent` rows under the parent
  session and parent run, so a `task` child no longer disappears from the
  timeline.
- **A session has one writer** — `Runtime` now takes a `SessionLease` when it
  binds a session: a second live runtime in the same process is refused with
  `SessionLeaseBusy`, and an advisory lock under `~/.zenagent/locks/` covers a
  second CLI process. `switch_session` checks before aborting the current run,
  so a busy target leaves the session and its run untouched. Read-only
  transcript snapshots are unaffected.
- **Approvals are correlated by lookup** — slot approvals and swarm approvals
  register with a shared `ApprovalRouter` carrying `project` / `agentId` /
  `runId` / `workItemId` / `taskId`. The host resolves `approval` and
  `supervisor op=approve` through the registry, with the old prefix/slot path
  retained as a compatibility fallback.
- **One dispatch entry point** — `supervisor op=dispatch` mounts the mode's
  dispatcher (`ZenDispatcher` / `SwarmDispatcher`). A refusal is typed:
  `dispatch_rejected` for a policy refusal (unknown role, busy worker) and
  `dispatch_unavailable` when the fleet or room is closed. The ack names worker
  status or task ids, never a fabricated run id; the real run identity is
  written by the runner when it starts.
- **Swarm work items** — a room thread plus an append-only `work_items.jsonl`
  table. The run unit becomes `(agent, work item)`: each pair owns a runtime
  and a session, so one agent can work two jobs without sharing context.
  Rounds carry `workItemId` and `runCost`, chains rebase at the item boundary,
  and the desktop gains a work item panel with human scoring, closing and an
  ad-hoc section. Archived rounds replay from disk when no runtime is live.
- **Swarm idle runtimes are reclaimed** — a `(role, work item)` runtime now
  closes after `[swarm] runtime_idle_s` (default 600 s, `0` disables) once it
  has no run in flight, no queued round and no pending manifest apply. The
  session file remains the fact source; the next round rebuilds the runtime.
  This stops resident runtimes and their MCP children from growing with room
  history.

### Changed

- **Zen lives in its own slot, so it no longer needs an idle project** — entering
  zen used to swap the routed slot's session for the Router and therefore had to
  refuse a busy slot (`zen_busy`, "zen needs an idle session"); a running turn
  blocked the mode switch. Zen is now a host-level concept like the swarm room:
  the project's Router gets a dedicated slot (the sibling-slot path `session
  resume` already uses), the coding slot keeps its session and its run, and the
  foreground simply moves. Leaving zen closes the fleet and hands the foreground
  back to the pre-zen slot, closing the router slot unless it is still running a
  turn. An evicted router slot pushes `zen_fleet enabled=false` instead of
  leaving a stale roster on screen.
- **The desktop swarm composer posts through the supervisor** — the room now
  sends `supervisor op=dispatch` with `mode=swarm`, including `ref` and
  `images`, instead of a room-specific request. The old `swarm op=post` family
  stays for compatibility; both meet in `SwarmManager.post`, so mentions,
  guardrails and the task table are identical.
- **A retry only replays an attempt nobody has seen** — the pre-content events
  of an attempt are held until the first `text_*`/`thinking_*`/`toolcall_*`
  event, at which point the attempt streams straight through. A connection
  failure therefore retries invisibly, and enabling retries no longer disables
  token streaming. A failure after content has streamed is not retried, because
  a second attempt would repeat output already on screen.
- **The desktop spawns its child with `--retries 3`** — the GUI now rides out a
  short uplink drop instead of stopping the run. Streaming is unaffected by the
  rule above.
- **Retries are visible in the transcript, and a failed run ends inline** —
  every swallowed attempt is announced as a `retry_attempt` event (attempt N of M, the
  backoff, the raw provider error), so the desktop renders
  `正在重试模型请求 (2/3) · 1s ›` with an expandable list of the failed attempts
  instead of a silent gap. When the attempts are spent the row settles as
  `已重试模型请求 (2/3)` and the classified run failure lands directly below it
  as `本轮运行失败 …` — the line that used to pop up in the notice banner. The
  banner stays for failures with no turn to sit in (boot, export, RPC refusals).
- **Leaving Zen stops the fleet** — Coding and Swarm are plain sessions again:
  the fleet is disabled and the pre-zen session restored, so no router survives
  outside Zen. The "keep the fleet running after leaving Zen" setting is gone.

### Fixed

- **`supervisor status` lists the initial slot** — the project's first coding
  slot (the one `zen rpc` starts with) was never registered, so status reported
  every other live slot but never the first one. It is now registered at host
  construction.
- **A lease conflict is a user-facing error** — the desktop maps
  `session_lease_busy` onto the existing session error copy instead of showing
  the raw code.
- **Zen's router surface stays on the Router** — fleet tools, the router prompt
  note and worker reports now require the active session to be the project's
  Router. Switching to another session (or opening a new one) no longer turns a
  coding chat into a router.
- **Spawned workers resume their own transcript** — the first dispatch
  materializes the registered session path instead of letting `resume` open a
  `-N` sibling, so worker identity and context no longer diverge.

## v0.13.4 — 2026-11-12

**Provider connection failures no longer end a run silently.** An intermittent
TLS reset on the gateway reached the agent as `ConnectError('')`; the run
stopped with no banner and an error string that named nothing.

### Fixed

- **Empty transport errors keep their cause** — when httpx raises an exception
  with no message, the stored error falls back to the underlying cause (e.g.
  `EndOfStream()`), so the failure is debuggable.
- **Connect failures are classified as transient** — `ConnectError`,
  `EndOfStream`, `ECONNRESET` and SSL handshake failures now match the retry
  whitelist when `--retries` is enabled.
- **The desktop surfaces run failures** — `status.last_error` raises the
  notice banner once per distinct message, and the next run clears it; the
  TUI and REPL already did.

## v0.13.3 — 2026-11-12

**The swarm room composer is now the same input as coding and zen**, without
losing the room's role/`@`-delegation model: one plate, per-project drafts,
quotes, attachments and a command table on top of parallel task dispatch.

### Added

- **Swarm composer parity** — quote a room message as context, attach images that fan out to every role a message delegates to, and use a room command table (`/reload`, `/reset`, `/stop`, `/help`).
- **Send preview before dispatch** — the composer names the roles a post will
  delegate to (with their models), the task count, and the surprises: a busy
  role queues its task, a non-vision role cannot take the images. Images
  require at least one mention, or the send is refused in the composer.
- **Refusals stay editable** — a rejected post keeps the draft, quote and
  images on screen and shows the host's reason under the plate.
- **Quotes are linked context** — a quoted message travels as a snapshot into
  every task prompt it dispatches, and its quote card names the author and
  flashes the original message in the feed on click.
- **Attachments are visible in the room** — posted images render as chips
  under the message.

## v0.13.2 — 2026-11-12

**Every non-destructive multi-agent knob is now in Settings.** Zen and Swarm
own their parameters instead of hiding them in `config.toml`, and the separate
Settings → Agents page is folded into Settings → Swarm.

### Added

- **Settings → Zen** (`[zen]` table): worker concurrency (`max_concurrent`),
  report batching window (`batch_window_s`), per-report character cap
  (`report_limit`) and the worker permission mode (`worker_mode`:
  `inherit|ask|plan|zen`). `task.timeout_s` — the per-run watchdog the fleet
  relies on — is presented on the same page.
- **Settings → Swarm** (`[swarm]` table): room concurrency (`max_concurrent`),
  delegation chain depth (`max_chain_depth`) and cumulative chain spend cap
  (`max_chain_cost`).
- Settings knobs grow a `str` kind with `choices` (rendered as a select) so
  enum-valued config uses the same editor and managed writer as numbers.

### Changed

- **Settings → Swarm now hosts the role roster.** The Swarm page merges the
  project context (path + credential health with a jump to Models), the room
  guardrails, the project role roster (same CRUD and editor as the room
  sidebar), and the global library copy entry. The room sidebar stays the
  primary entry.
- **Zen/Swarm knobs apply on next enable/rebuild**: fleet changes land the next
  time the fleet is enabled; swarm policy changes close idle rooms so the next
  room request rebuilds with the new policy, while running tasks keep their
  existing limits.

### Removed

- **Settings → Agents tab**: roles are managed from Settings → Swarm and the
  swarm room sidebar; the third entry duplicated the same roster and editor.

### Fixed

- **Worker reports reach the router as text again**: `_last_report` tested for a
  `role` attribute the message dataclasses do not carry, so every report fell
  back to 「worker 结束但未给出文本报告」 and `report_limit` never applied
  (`zenagent/app/zen/fleet.py`).

**One composer across Coding, Zen and Swarm.** The room no longer ships a bare
IM-style box next to the coding capsule.

### Changed

- **Desktop**: the capsule—drag-to-grow height, auto-growing draft surface,
  token boxes, anchored option menu, attachments rail and the Enter/⌘Enter
  policy—is one shared `ComposerPlate` (`desktop/src/ui/composer/`). Coding and
  Zen keep their attach/mode/model/context controls; Swarm binds the same plate
  to `swarm post`, with `@` listing room roles and role mentions boxed in the
  agent accent. Approvals and ask cards now sit above the same plate in every
  mode, and the room draft survives mode switches without mixing with chat.
  `swarm.send` is gone with the old text button; the send/steer/stop labels are
  the shared composer keys.

## v0.13.1 — 2026-11-12

**Desktop shell restyle, a clearable todo dock, and a README that explains the
three modes.** One new session op; no other kernel API changes.

### Added

- **Clear todos** (`clear_todos` session op): agents sometimes end a turn with
  rows left in the checklist HUD, so the dock now carries a clear button that
  empties the tool's memory and the session sidecar together
  (`zenagent/app/chat.py`, `ops_session.py`, desktop dock).
- **Coding / Zen / Swarm in the README**: the Desktop section introduces each
  mode and ships re-captured English screenshots (hero, Zen, Swarm, review).
  The notification-bell shot was dropped — the bell is not a feature worth a
  landing-page shot. The dev bridge can stub the session list for fixtures.

### Fixed

- **Terminal black seam**: xterm.css paints `.xterm-viewport` `#000` while the
  themed background rides on the scrollable element above it, so the sub-row
  remainder FitAddon leaves at the bottom showed as a black line. The legacy
  layer now follows the palette, and both layers are pinned in e2e.

### Desktop

- **Layered shell**: a derived `--ds-*` layer (surfaces, hairline, tint, radius,
  shadow, motion) built with `color-mix` over the existing `--dsw-*` palette, so
  every theme keeps its tone. Sidebar and conversation column read as one shell
  with a rounded-cut seam and a soft cast shadow instead of divider lines, and
  the mode switcher moves a single thumb. Settings, composer, transcript and the
  right panel adopt the same layer; `pnpm lint:tokens` gates the new files.

## v0.13.0 — 2026-11-12

**Zen 模式 × Swarm 多角色运行时（双分支集成 + 按项目房间 + 模式感知侧边栏）**

**Merge note.** 集成 feat/zen-mode 与 feat/swarm-runtime；模式状态统一为
`workspaceMode` 三态（zen 的 ✨ 开关由三态切换器收编）；zen 离开行为默认改为
后台继续，可在 Settings→Zen 切回"离开即停"（老用户可见的行为变化）。

### Zen 模式（Router 统筹，dsh super-agent 双层架构）

**Zen mode.** 三态切换器（Coding/Zen/Swarm）切到 Zen 启用；持久化于
`zen.workspaceMode`（zen 分支旧 key `zen.ui.mode` 自动迁移）。
进入 Zen 后每个项目只有一个交互会话（Router session），项目下其余会话成为持有
任务焦点的 worker：Router 通过六个 fleet 工具异步派工、查状态、停止、设焦点、
新建 worker；worker 回合结束后报告以 `[zen:worker …]` 消息自动回注 Router
会话并**唤醒新回合**（`ChatController.deliver`：流式中 steer 注入当前回合，
空闲时 submit 开新回合，压缩/忙态排队），且**同窗完成的多个报告合并为一条
消息**（fleet 层 `batch_window_s` 缓冲 + flush，dsh 批处理：一个回合点评整批
而非一条报告一个回合）——Router 无需用户介入即可消化 worker 结果；Router
侧纪律提示词禁止等待与轮询。这是对 v0.12.2 移除
的 taiji 编排层的重建：fleet 挂在 slot 上而非进程级单例，没有 worktree/合并门，
没有派工面板——编排逻辑主要活在提示词与工具里。

#### Added

- **Backend** `zenagent/app/zen/`：`roster.py`（`.zen.json` 名册侧车：role/focus，
  与 `.titles.json` 同族）、`fleet.py`（`ZenFleet`：`dispatch/stop/focus/spawn/
  roster/close`，`asyncio.Semaphore` 并发上限默认 3，worker 经
  `prepare(views=False)` 复用既有 session 文件落盘）、`tools.py`（`fleet_list/
  fleet_dispatch/fleet_status/fleet_stop/fleet_focus/fleet_spawn`，无 fleet 时
  降级文本）、`prompts.py`（Router 纪律与 worker 派工提示词）。
- **Runtime**：`runtime.zen_fleet` 槽位；`_recompose` 在 fleet 存在时并入
  fleet 工具；`_prompt_with_mode` 追加 Router 纪律块。
- **RPC 协议 v3**（`PROTOCOL_VERSION` 2→3，双端同步）：新 request kind
  `zen_fleet`（ops：`enable/disable/state/transcript`；busy 时 `zen_busy`
  拒绝）与服务端主动 `zen_fleet` 名册帧（fleet 状态变化即推送）。enable 切到
  项目 Router 会话（复用最新或新建并写入名册），disable 关 fleet 并恢复原
  会话；slot 在 fleet 有活跃 worker 时 pinned（不被 LRU 驱逐），slot 关闭先
  收尾 fleet。
- **Desktop**：Zen 开启时（三态切换器）sidebar 会话区换成名册
  区渲染项目名册（Router 行 + worker 行：状态点/焦点/状态，`data-worker-row`）；
  只读 worker transcript 抽屉（`zen_fleet op=transcript`，ESC/点击遮罩关闭）；
  `zenStore`/`zenSidebar` 纯函数与 `syncZenState`（boot/切换按持久化开关重放
  enable，绝不自动 disable）。
- **Docs**：`docs/guide/zen-mode.md`（用户指南）。

#### 架构图（architecture-full.html / architecture.md）

- **增**：app 层新节点 `zen`（`app/zen/`，tooltip 含 fleet/roster/tools/prompts
  四文件职责）；三条新边 `rt→zen`（zen_fleet 槽位）、`zen→prep`（worker
  prepare()）、`zen→chat`（报告回注 steer）。
- **改**：`rpc` 节点 tooltip 增 `ops_zen(zen_fleet …)`，协议 v2 → v3；模块表
  新增 `zenagent/app/zen/` 行。
- **删**：无。

### Swarm 多角色运行时

**A multi-role swarm runtime.** A team room where several configured agents work
side by side: each role has its own manifest, session and workspace, tasks are
assigned by `@` mentions, and finished runs post their result back to the room.
The desktop gains a Coding / ZEN / Swarm mode switcher; ZEN is a per-project
router session whose worker fleet runs the project's other sessions and reports
each result back into the router conversation.

#### Swarm

- **Role manifests** (`zenagent/app/swarm/roles.py`): `~/.zenagent/agents/<id>/`
  holds `manifest.json`, `prompt.md` and optional `skills/`. A role pins its
  model, thinking level, system prompt, skills, MCP servers, plugin references,
  tool allowlist, root, turn/cost limits and mode. `${KEY}` placeholders resolve
  from `~/.zenagent/settings.json`; a missing key only skips that MCP server.
  `inheritProject` defaults to `false`, so a role is an isolated profile; its
  default root is `~/.zenagent-workspaces/<id>/`, outside the protected
  `~/.zenagent` fence. A role whose runtime cannot be built (unknown model,
  broken MCP) is skipped with a room note; the other roles keep working.
- **Room and task log** (`room.py`): `~/.zenagent/swarm/room.jsonl` and
  `tasks.jsonl` are append-only; startup replays them into memory, and every
  non-terminal task is appended as `failed(interrupted)` with a room note
  (never silently resumed or rerun). Role sessions live under
  `~/.zenagent/swarm/agents/<id>/sessions/`, not in the project session list.
- **Delegation by `@`** (`router.py`, `protocol.py`): any room message that
  mentions `@role` creates a queued task with `chainDepth = parent + 1`;
  unknown mentions are kept as text. Each agent runs one task at a time
  (global cap 3). The run's final text is automatically posted as the result;
  `swarm_post` posts mid-run. There is no automatic receipt — @ the role you
  want to see the result, exactly like any other delegation. An agent message
  that mentions `@you` raises a desktop notification; it creates no task.
- **Structural gates**: chain depth 8, chain budget $5, per-agent inbox 16,
  concurrency 3. A refusal is a room system message and creates no task.
  Tool approvals reuse the existing approval channel, tagged with `agent` and
  `task`, with a 120 s timeout (refused under `ask`, auto-approved under `zen`).
- **RPC** (`cli/rpc/ops_swarm.py`): one `swarm` request family
  (`list` / `post` / `cancel` / `retry` / `reset` / `transcript` / `roles` /
  `reload`); a role
  is addressed by `roleId` because `id` is the request correlation id. Host-level
  `swarm:`-prefixed approval ids route before project slot lookup. A running
  role's agent events are broadcast as global `swarm_event` frames (task-stamped,
  same payload shape as coding's event frames), so the task detail can stream
  the run live — the role's session file only lands when the run ends.

#### Desktop

- **Mode switcher** (`Sidebar`): segmented Coding / ZEN / Swarm control backed by
  the persisted `workspaceMode`; ZEN opens the router conversation with a worker
  roster and a read-only drawer over each worker's transcript, and worker tool
  approvals surface in the shared approval panel. Collapsing the sidebar on a
  surface without a conversation topbar
  leaves a floating expand control in the topbar's lead seat, so the way back
  no longer disappears with the sidebar.
- **Swarm room** (`RoomPage`): message feed with per-role status dots, task
  pills and system notes; `@` autocomplete in the composer; right-side roster,
  task strip with cancel/retry, and the shared approval panel above the composer.
  Each task row keeps the list compact; selecting one opens its ID, creator,
  chain depth/cost, the source message, failure/cancel reason and retry
  origin as the conversation column itself — the room feed steps aside until the
  card is closed — with the row highlighted and a collapse action. The card's **run activity** streams live while the task runs: role events arrive as
  `swarm_event` frames and fold into the coding transcript's own row components —
  collapsible tool cards with input/output bodies, markdown text and reasoning —
  typewriter text and tool cards updating in place; when the task settles, the
  panel reconciles against the role session's transcript (the authoritative full
  view, sliced by the task's `[swarm]` anchor). The final reply appears there as the run's last
  turn rather than a second result block, and a reset or compacted role
  session reports the record as unavailable instead of failing. Every task
  transition — including `done`, `failed` and `cancelled` — now reaches the room
  as a `swarm_task` frame, so cancel no longer leaves the row on running.
  Role build problems are listed above the feed, and the roster's **Reload
  agents** action re-reads manifests at any time. Each roster row's **Configure**
  action and the roster header's **New agent** open the full role editor in a
  modal, so agents are managed where they run.
- **Role editor** (`agentEditor.tsx`, shared by the room and Settings): the
  complete manifest surface — validated id, persona, model/thinking, skills,
  plugins, MCP servers as validated JSON, tool allowlist, root, `inheritProject`,
  mode and turn/cost limits. MCP entries round-trip the manifest's `${KEY}`
  placeholders; resolved credentials never reach the desktop.
- **Settings → Agents** (`AgentSettings.tsx`): role list with
  ready / needs-credentials badges, the same create/edit editor and two-step
  delete.

#### Security

- Room messages are treated as external input and every tool call still goes
  through the permission gate; swarm does not relax it. Credentials stay only in
  `~/.zenagent/settings.json` (0600) — manifests hold `${KEY}` placeholders, and
  logs, RPC frames and room messages never echo secrets. A role's root is the
  cwd boundary of its tools; a role with bash/write tools is local code
  execution, and the form states so. A role runtime assembles only what its
  manifest declares — global plugins, skills and templates never load into it.

#### Architecture diagrams

- `docs/arch-gov/manifest.json` v4 — **41 nodes / 193 edges**:
  **added** node `app.swarm` (app cluster, 8 files, symbols `RoleManifest` /
  `SwarmStore` / `Router` / `TaskRunner` / `SwarmManager`); **added** edges
  from `app.swarm` to the agent kernel (`agent.loop`, `agent.rt`) and the app
  layer (`app.assembly`, `app.transcript`, `mcp`, `plugins`, `project`,
  `skills`, `config`, `settings`, `types`), plus `cli.rpc → app.swarm`;
  **changed** `cli.rpc` (+`host.py`, +`ops_swarm.py`, +`slot.py`,
  +`terminal.py`); **added** invariant: swarm only composes the existing kernel
  in the app layer, plugins stay one-way and credentials stay in settings.
- The interactive HTML assets are not refreshed in this entry; the node/edge
  data above is authoritative in `docs/arch-gov/graph.html`.

#### Changed — Swarm 房间按项目隔离

**Per-project rooms.** 一个项目一个房间：房间日志、任务、角色 session 与项目角色
配置都落在该项目下；`~/.zenagent/agents/` 保留为全局角色库，只作模板浏览与复制
来源。旧的全局房间不再导入，原位归档。

- **Locations**：房间与任务日志在
  `~/.zenagent/projects/<项目>/swarm/{room,tasks}.jsonl`（`project_state_root`）；
  角色 session 在 `.../swarm/agents/<id>/sessions/`，仍不进普通会话列表。项目角色
  配置进 `<项目>/.zenagent/agents/<id>/`——可提交、随仓库走；全局库
  `~/.zenagent/agents/` 只读，通过房间或 Settings 的「从角色库复制」拷入项目。
- **Frame contract**：每个 swarm 帧（`swarm_message` / `swarm_task` /
  `swarm_agent` / `swarm_notice` / `swarm_event`）都带 `swarm: true` 与 `project`
  （房间根）；桌面只把帧应用到对应项目的房间。审批/提问 id 带
  `<projectKey>:swarm:` 前缀，切到别的项目后仍能答到原房间。
- **Lifecycle**：宿主按项目持有房间（首次请求时装配），空闲房间按 LRU 关闭，超出
  常驻预算（`max_slots`）时回收；有 run 在飞的房间永不被回收。项目切换或进入
  swarm 模式时桌面重放 `swarm list`，房间页、任务条和审批都不再串项目。
- **Migration**：旧房间留在 `~/.zenagent/swarm/`，**不导入**（它的任务不属于任何
  项目）。一个尚无消息的项目房间首次打开时，房间顶部提示
  `legacy global room archived at ~/.zenagent/swarm/; new rooms are per project`；
  已有消息的项目房间不再提示。

### 模式感知侧边栏（Mode-aware sidebars）

**Mode-aware sidebars.** 侧边栏按 `workspaceMode` 三态分发：coding 保留原会话/
项目栏（`SidebarCoding`），zen 与 swarm 各自换成「紧凑项目下拉 + 模式内容」。
项目下拉（`ProjectSwitcher`）为 zen/swarm 共享，复用既有 `openProject` 切换与
`pickProjectFolder` 打开文件夹，键盘可达（ArrowUp/Down/Enter/Esc）。swarm 的
名册与任务索引从房间右栏搬入侧边栏，房间页改为单列（只留消息流/任务详情/输入框）。
`swarmStore.load(project)` 按请求项目加载并记录 `loadedProject`（latest-request
令牌丢弃过期应答），与按项目隔离的后端房间（见上）对齐：切项目只重放目标项目的房间。
ModeSwitcher 增加跨模式活动指示：zen fleet 运行时的圆点、swarm 进行中任务计数
徽标（只读 store，不预载房间）。

#### Added

- **Desktop** `ProjectSwitcher` / `ZenSidebar` / `SwarmSidebar` / `SwarmRoster` /
  `SwarmTasks`（+ `SwarmPanels.module.css`）：zen/swarm 侧边栏与搬移后的面板。
- **Desktop** `swarmStore`：`load(project)`、`loadedProject`、`selectedTask` /
  `selectTask`、`clearRoomUi`，纯函数 `swarmLoadPlan` / `swarmActiveCount`。
- **Desktop** ModeSwitcher 活动指示（`data-zen-active` 圆点 / `data-swarm-badge`
  计数）与 `workspace.zenActive` / `workspace.swarmActive` 文案（zh/en）。
- **Test** e2e：zen 项目切换/打开文件夹、swarm 切项目重列并关旧详情、存角色保留
  打开的详情、两枚活动指示；`playwright.config.ts` 端口可配（`ZEN_E2E_PORT`），
  并行 worktree 各跑各的 dev server，不再误复用兄弟检出的服务。

#### Changed

- **Desktop** `Sidebar` 拆壳：coding 主体原样迁出至 `SidebarCoding`，壳只留
  header / ModeSwitcher / 分发 / footer；swarm 分支由 coding 侧边栏改 `SwarmSidebar`。
- **Desktop** `RoomPage` 瘦身至 428 行：删名册/任务条/角色编辑/右栏，任务选择态
  改读 store，单列布局；房间加载职责移交 `SwarmSidebar`（房间页不再自行加载），
  `Settings → Agents` 视图复用同一 load-on-switch 清房纪律。

## v0.12.2 — 2026-11-10

**Taiji removed.** The 太极 multi-worker orchestration layer is gone; zen is back
to a single-agent coding harness. Entries below that describe how taiji worked
are kept as history. Per-project runtime slots, background session runs,
project ops, and the yin-yang brand mark are unaffected.

**In-place update from Settings.** The About page now carries an update button
beside the manual check, so a found release can be installed without going
through the sidebar notification.

### Removed

- **Orchestration backend**: `zenagent/app/taiji/` — the Router session
  singleton, per-root `TaijiSupervisor`, worker worktrees/branches,
  deterministic merge gate, dispatch board and its registry/claim/transcript
  layers — along with the runtime hooks that armed them (`router_tool_gate`,
  worker milestone injection, fleet/lock claims, `TaijiClaim` on every slot).
- **Router prompt surface**: the session-gated `taiji_router` block and the five
  worker tools (`spawn_worker`, `message_worker`, `kill_worker`,
  `merge_worker`, `list_workers`). `PROMPT_VERSION` moves to 2026-11-10.1; the
  remaining blocks are unchanged.
- **RPC surface**: `ops_taiji.py` / `TaijiOps` and the `taiji` request kinds.
  The host and slot lose their claim plumbing: eviction no longer reserves a
  slot for a project's taiji claim, `project close` closes every slot of the
  project, and session-resume routing behaves as before.
- **Desktop**: the right-rail dispatch board, the ☯ composer chip,
  `taijiStore`, the taiji error codes and strings, the dev-bridge fixtures and
  their unit/e2e tests. `REQUEST_KINDS` no longer advertises `taiji`.
- **Docs**: the taiji brief, design spec (D1–D7), P0–P3 plans, and the worker
  demo.

### Internal

- **Tests**: the ten `tests/test_taiji_*.py` modules are gone; the host/slot,
  RPC-contract, layering, prompt and session suites now exercise ordinary
  sessions only.
- **Architecture**: `manifest.json` drops the `app.taiji` node, its nine edges
  and its `cycles_seen` entry, and `deps.json`, `brief.md`, `nodes.md`,
  `graph.html` and `architecture-full.html` were regenerated without the taiji
  band. The health baseline was re-registered 112 → 109: seven taiji violations
  resolved, and the pre-existing v0.12.1 LOC drift (runtime/server/session and
  tests) recorded at today's values.

### Desktop

- **Update button on the About page** (`desktop/src/ui/pages/SettingsPage.tsx`):
  beside 检查更新, a same-style 更新 button installs a found release in place
  through the shared updater store (download + restart), with the same guards
  as the sidebar notification — disabled while a turn runs, an approval waits,
  or no newer release is cached. Installs that cannot replace themselves
  (.deb) keep the notification's download link instead.

## v0.12.1 — 2026-11-10

**Background-parallel sessions.** Switching sessions inside one project no longer
aborts the run in flight: the old session keeps executing in its own resident
slot while the new one can be read and prompted.

### Sessions

- **Per-session slots** (`zenagent/cli/rpc/host.py`): the registry is keyed per
  slot (`<project_key>`, `<project_key>#2`, …) and each project remembers which
  slot its plain requests land on. `session op=resume` is intercepted by the
  host: an exact holder is activated untouched, a resume into the session the
  slot already holds is a no-op, an idle slot loads in place, and a busy slot on
  another session gets a sibling slot instead of aborting. Eviction never drops
  the slot owning a project's taiji claim while siblings live, and
  `project close` closes every slot of that project.
- **Slot-unique request ids** (`server.py`, `slot.py`): approval/ask ids are
  prefixed with the slot identity (`<slot key>:aN` / `qN`), so answering a
  background card resolves the exact slot. Every frame also carries the
  `session` it was produced for.
- **Taiji and shared resources**: only a project's first slot claims the fleet
  and host lock; the supervisor's chat target follows the taiji session and
  unbinds when its slot closes. LSP clients join the background job manager in
  being refcounted, so closing one slot does not stop a sibling's language
  server.
- **Desktop routing** (`frames.ts`, `pendingProject.ts`, `appStore.ts`): frames
  and pending approvals/asks are filtered by both project and session, usage
  deltas keep a per-session baseline, and `session resume` is sent directly so
  a held session's run is never touched.

## v0.12.0 — 2026-11-10

**One runtime per project, one host for all of them.** The runtime stops treating
the process working directory as its identity: every `Runtime` carries an
explicit project root, one `zen rpc` host keeps resident slots for several
projects, and the desktop switches between them without respawning the child.

### Project-scoped runtime (phases A–C)

- **Explicit project root through the runtime** (`RuntimeOptions.root`):
  bootstrap resolves `Runtime.cwd` (tools, status, relative file operations) and
  `Runtime.root` (nearest `.git`; sessions, config, MCP, skills, templates,
  memory, permission policy) once, then threads them through sessions, tools,
  commands, chat status, and RPC handlers. The CLI keeps `os.chdir` only as a
  compatibility shim; nothing in the runtime reads `Path.cwd()` as identity.
  Behavior-preserving — no wire change, `PROTOCOL_VERSION` stays `2`.
- **One host, resident slots** (`zenagent/cli/rpc/host.py`): the stdio loop owns
  an `OrderedDict` of `RuntimeSlot`s keyed by `project_key(root)`, each wrapping
  one runtime, chat, and RPC surface. Requests may name a `project`; a missing
  field means the active slot, so v2 clients keep working. Slots are evicted LRU
  beyond 4 and never while busy or while a taiji worker is queued.
  `project open|switch|close|relocate` ops; refusals are stable codes
  (`project_busy`, `project_invalid`, `project_failed`, `no_project`).
- **Project-tagged frames and ids**: every emitted frame carries its `project`,
  approval/ask ids are prefixed with the slot key (`<project_key>:aN` / `qN`),
  and background-slot frames are filtered client-side by `frameBelongsTo`.
- **Per-root taiji supervisors and job scoping**: taiji becomes a registry keyed
  by project root; a slot claims and releases its project's host lock with its
  lifecycle. Background job views are scoped to their runtime workspace.
- **Desktop resident switching** (`appStore.ts`, `projectPanes.ts`):
  `openProject` sends `{type:'project', op:'switch', root, resume?}` instead of
  `rpc_stop`/`rpc_start`; an LRU of up to three transcript panes paints the
  target's cached transcript synchronously, then revalidates it in the
  background. A warm slot ignores `resume`, so the client follows up with one
  `session resume` when the returned session differs; a refusal restores the
  previous pane. The Rust shell keeps its single child — a crash still lands on
  the existing exit screen and `rpc_start` replace path.
- **Project-scoped approvals and asks** (`pendingProject.ts`): every queued
  approval and ask carries its project; only the active project's (plus untagged)
  entries render, while entries for other projects stay queued for their own
  project.
- **Proven end to end** (`desktop/e2e/app.spec.ts`): switching A → B → A spawns
  no process (`starts.length === 1`), paints cached rows before the delayed
  revalidation adds the rest, and a warm switch to a session the slot is not on
  issues exactly one follow-up `session resume`.

## v0.11.1 — 2026-11-10

### Plugins — declarative connector packs

- **A plugin is a package, a connector is a product** (`zenagent/plugins/`): a
  directory with a strictly validated `manifest.json` (id, version,
  `contributes.mcpServers` / `skills` / `extension`, `credentials`,
  `setup.requiresRuntime`) plus optional skill and extension files. Install is
  the strict gate (fields named on error, zip path-traversal and size checks);
  discovery re-checks defensively and skips only the broken plugin.
- **One-way by design**: zen → plugin MCP server → external app. `zenagent/plugins/`
  never imports `mcp` / `app` / `cli` / `agent` / `tools` / `providers`; only
  `zenagent/app/plugin_wiring.py` translates contributions into the existing MCP
  manager (`tests/test_plugin_layering.py`). Plugin servers are named
  `<plugin-id>.<server-key>`.
- **Three official connectors** ship in-package and install from Settings →
  Plugins: 钉钉 (MCP service URL), 飞书 (App ID/Secret via `npx
  @larksuiteoapi/lark-mcp`, Node 18+), 企业微信 (robot MCP URL, 7-day document
  grant). Each carries its own `setup.md` guide and skill.
- **Desktop Settings → Plugins** (`PluginSettings.tsx`, `pluginApi.ts`, new
  `plugins` RPC op): catalog cards, install from catalog or local path, enable
  toggle, two-step uninstall that names the credential deletion, credential
  drawer (secret masked, "saved — leave blank to keep"), status badges
  (`待配置` / `连接失败` / `已连接` / `就绪` / `已停用`), and a
  "本轮对话结束后生效" banner when a streaming turn defers the apply.
- **Credentials stay local and silent**: only `~/.zenagent/settings.json` (0600)
  under `plugin:<id>:<KEY>`; manifests, project files and the environment cannot
  supply plugin credentials; values never echo through logs, RPC frames or the
  UI, and key-embedded URLs are masked at the MCP error source
  (`zenagent/mcp/redact.py`).

### Architecture diagrams

- `docs/arch-gov/manifest.json` v3 — **41 nodes / 190 edges**:
  **added** node `plugins` (`data-node="plugins"`, base cluster, 6 files,
  symbols `PluginManifest` / `ResolvedContributions`);
  **added** edges `app.assembly → plugins` and `cli.rpc → plugins` (import),
  `plugins → settings` (credentials, hidden);
  **changed** `app.assembly` (+`plugin_wiring.py`), `cli.rpc`
  (+`ops_plugins.py`, +`errors.py`), `mcp` (+`redact.py`); registered the app
  package cycle's new member and the `plugins ↔ plugins.install` facade cycle;
  **added** invariant: one-way plugin calling + the `plugins/` import ban.
- The interactive HTML assets are not refreshed in this entry; the node/edge
  data above is authoritative in `docs/arch-gov/graph.html`.

## v0.11.0 — 2026-11-10

**A hardened IPC boundary, a startup path that always reveals, and paged
transcripts.** Closes the desktop architecture review end to end: every error
that crosses the wire is a stable code with no path or traceback, the shell
boots hidden and reveals after first paint with an unconditional fail-safe,
long transcripts and lists load in bounded windows, and the RPC protocol gains
additive paging fields while staying `PROTOCOL_VERSION = 2`.

### Security

- **Errors cross as codes, never as payloads** (`zenagent/cli/rpc/errors.py`):
  RPC frames now carry a stable snake_case `code` plus a short, path-free
  message; only the op, an errno and a basename may travel in `params`, and
  the raw exception stays in the server log. Every previously leaking site
  (`ops_session`, `ops_config`, `ops_files`, `ops_taiji`, `server`) routes
  through the shared `error_frame`/`failure_frame`; Rust spawn errors strip
  absolute paths too. The desktop localizes each code, and busy/invalid
  refusals keep their authored copy as distinct codes.
- **The smallest Tauri surface that still works** (`capabilities/default.json`):
  six permissions, one dialog service owns the picker command, and no bare
  `invoke(` remains in a component.

### Fixed

- **The window always appears**: `visible:false` startup prewarms the shell
  environment, reads initial state in parallel and reveals after first paint —
  plus a 1.8s fail-safe for a boot that never reaches ready and a shared
  revealer that retries a rejected show. Event listeners release what they
  attached when registration fails and retry on the next start; the composer's
  drop listener is removed on remount.
- **Start, stop and relaunch leave the main thread**: the Tauri commands are
  async and their blocking work runs on `spawn_blocking`, so IPC never freezes
  the webview.
- **Subagent transcripts follow the live tail** and refresh tool cards that
  settle in place; a refused command shows its error once.

### Changed

- **Transcripts page backwards** (`zenagent/cli/rpc/ops_session.py`,
  `desktop/src/state/transcriptWindow.ts`): the tail loads first (15 rows,
  60 steady, grow 40), older pages use an absolute cursor (`limit`/`before`/
  `total`/`hasMoreBefore`), and the subagent poll accepts `after`/`total`
  while re-sending earlier rows that are still running. Identity merges keep
  open cards stable; a shrinking page resyncs instead of blanking.
- **Long surfaces load in bounded batches**: the palette mounts at most 50
  session hits, sidebar projects expand 10 rows per page, Files/Memory reveal
  200/100 rows at a time, and secondary surfaces are lazy chunks (15 in the
  build).
- **The dev server ignores `src-tauri/`** so a cargo rebuild no longer
  reloads Vite.

### Added

- **A style-token guard** (`scripts/check-style-tokens.mjs`): scans every CSS
  module for raw colour literals outside the token layer — every colour
  family, alpha included — with unit tests and stale-baseline reporting.
- **A browser dev shim** (`desktop/src/dev/bridge.ts`): one mock bridge shared
  by e2e and `pnpm dev:browser`, so the shell can be exercised without Tauri.

### Internal

- Typed RPC client (`send<T>`, one bridge cast site), typed `LimitsResult`,
  `relaunchApp()`; no new runtime dependencies.
- Desktop version follows `pyproject.toml` through
  `scripts/sync-desktop-version.py` as before.
- The LOC budget allowlist re-registers what the review legitimately grew —
  `ops_config` 940, `appStore` 1011, `messages` 1122, and the new
  `dev/bridge` 924 — per the gate's grow-only re-registration rule.

### Architecture diagrams

- **No nodes or edges added or removed.** `cli/rpc` gains shared error frames
  and transcript paging (tooltip only); the new desktop modules (`windowShow`,
  `transcriptWindow`, `subagentPage`, `dev/bridge`) sit inside the existing
  `desktop` grouping and do not warrant new module-level nodes. `errors.py`
  belongs to the `cli/rpc` node.

## v0.10.1 — 2026-11-09

**[limits]: the tunable budgets, and a settings page for them.** The prompt /
loop budgets that used to be module constants (`MAX_INDEX_BYTES`,
`_MAX_TURNS`, `MAX_OUTPUT_BYTES`, …) are one `[limits]` block of
`config.toml`, edited in the desktop settings page's new "参数与预算"
(Limits & budgets) tab or by hand — same file, same validation.

### Added

- **`[limits]` in config.toml** (`zenagent/limits.py`): a registry of 8 knobs
  in four tables (`skills` / `context` / `agent` / `tools`), each with a safe
  range, a default, a unit and an apply timing ("immediate" vs "next
  session"). Global-only like `[safety]`/`[backup]`: a committed project layer
  that sets it fails startup. Out-of-range values error loudly; never clamped.
- **The desktop "参数与预算" tab** (`LimitSettings.tsx`): every knob grouped
  Skills / Context / Agent / Subagents / Tools, with the config file path (+
  copy), per-knob description, default, apply timing, a "overridden this
  session by --max-turns 20" chip when a CLI flag wins, and reset-to-default
  (= delete the key). The page is read-only until 修改; 保存 submits every
  changed knob as one all-or-nothing batch, and one out-of-range value blocks
  the whole save. Backed by the new `{type:'limits', op:get|set|reset}`
  RPC op (`zenagent/cli/rpc/ops_config.py`), pinned into the TS
  `REQUEST_KINDS` contract.
- **`zen doctor` reports non-default limits** as a read-only line, so
  headless sessions can explain their own budgets.
- `[task]` (subagent budgets, shipped earlier) joins the same page and the
  same writer, so subagent max_turns / timeout / cost / transcript retention
  are editable at last.

### Changed

- The surgical writer (`write_managed`) replaces only the `[limits.*]` and
  `[task]` lines of `config.toml`; every other byte — comments, order, blank
  lines — is preserved, keys from a future build are refused instead of
  silently deleted, and writes go through temp-file + rename.
- Wiring is explicit-parameter injection, not a global: `skills_prompt_index`,
  `load_context_files`, `should_auto_compact`, `apply_result_budget`,
  `Agent(loop_guard_threshold, max_result_bytes)` and `base_tools` take their
  budget from `runtime.user_config`; `MAX_INDEX_BYTES` is now 12288 (the 4 KB
  cap silently dropped 26 of 48 installed skills from the prompt).

## v0.10.0 — 2026-11-08

**太极 (Taiji): one Router session, many workers in parallel git
worktrees, and a board that shows the whole parallel state.** This release
also lands in-place context compaction, in-place project switching, a
read-before-write gate on the file tools, and four switchable desktop theme
palettes.

Taiji's identity is `task = branch = worktree = worker session`: git is the
only task-state store, and the right rail is the projection of it. The
person keeps talking to one Router session; workers do the editing.

### Added

- **The taiji orchestration layer (`zenagent/app/taiji/`).** A per-project
  `taiji` session singleton ("太极 Router") guarded by a host lock (`taiji.lock`
  records the pid; a live pid refuses a second host, a dead one hands the lock
  over without touching the other's file), a worker registry with atomic
  writes (mkstemp + `os.replace`) and reconciliation against
  `git worktree list` — a cold start turns stale `running` rows into
  `interrupted`, and a vanished worktree either drops the row or marks it
  interrupted, never silently resurrects it. One supervisor per host owns the
  fleet: spawn (branch + worktree + `zen rpc` child, rolled back together when
  the spawn dies halfway), message, kill, merge, wait-idle, close. Merging is
  always preceded by "base branch checked out in the main worktree and the tree
  is clean"; a conflict aborts the merge and degrades to an acceptance question,
  so a user's checkout never keeps a `MERGE_HEAD` or conflict markers.

- **Router↔worker RPC over JSONL, versioned by handshake.** Workers run
  `zen rpc` and speak line-delimited JSON with an incrementing `w{n}` id per
  request; the handshake asserts `protocol_version == 2` and refuses a worker
  from a different vintage instead of talking past it. The transport is
  injectable, so the client is testable in-process — and one test now spawns a
  real child, because injecting a loopback everywhere is exactly how the reader
  task stayed broken.

- **Five Router tools, assembled only for the taiji session.**
  `spawn_worker`, `message_worker`, `kill_worker`, `merge_worker`,
  `list_workers` are composed in by `_recompose()` when the active session is
  the taiji one (and re-composed on session load/resume, so a restored session
  gets them back). Each finished worker turn injects one milestone line into
  the Router (`[worker task/<slug> · ok] <summary ≤200 chars> · <time>`), which
  is how the Router learns about work it cannot see.

- **A Router that directs instead of editing.** Three layers now hold the
  contract, because the brief's "执行都在 worker" lived only in docs and the
  Router once answered a GUI task with 26 edits and two commits straight to
  main: a session-gated `taiji_router` prompt block (rendered only while the
  taiji session is active, so ordinary sessions stay byte-identical), a
  rewritten `spawn_worker` description that makes workers the default for any
  repository change, and a hard gate — the taiji session's tool set drops
  `edit_file`/`write_file` (`ROUTER_EXCLUDED_TOOLS` + `router_tool_gate`), so a
  model that ignores the prompt has nothing to ignore it with. `bash` stays for
  git inspection and read-only checks. Prompt version 2026-11-08.1.

- **Merge gates with real evidence.** Zen mode auto-merges work whose diff is
  at most 200 added+deleted lines (`AUTO_MERGE_MAX_DIFF_LINES`); anything
  larger, and every ask/plan session, stops at an acceptance question. An
  unknowable diff (git failing) is refused rather than guessed, and
  `merge_block_reason` tells the board why a merge would refuse (base not
  checked out, dirty tree, conflict history). The acceptance card carries a
  per-file `+/-` diffstat so the human decides on evidence, not on a summary.

- **Worker fleet management.** Three concurrent worker slots
  (`max_workers=3`) with the human's wake-ups and inbox chains running outside
  the slots so a person never queues behind background work; per-worker model
  routing (the Router session stays light, workers run a strong model); a
  message inbox that chains an arriving message onto the live turn instead of
  spawning a parallel one, and survives a host crash; structured attention —
  a worker that ends its turn with a question becomes an attention card with up
  to four quick-answer options, and the Router can answer on the person's
  behalf.

- **The taiji dispatch board (desktop right rail).** Rows are grouped by how
  much the person has to do — attention, acceptance, running, queued, history —
  so the top of the panel is always the next decision. Every band carries the
  actions for its state: quick answers and a Router hand-off on questions;
  merge or reject with diffstat evidence at acceptance; interject, two-step
  kill and transcript peek on running rows; cancel on queued; resume on failed
  ones. Ages render in the interface language (`mm:ss` under an hour, coarse
  spans after), and the board projection runs off the event loop with a guard
  against stacking slow polls. An armed-but-empty board is a real on-ramp: it
  explains that the composer below *is* the Router, and one button drops a
  sample task into the draft.

- **In-place context compaction.** `/compact` and auto-compaction now append
  the summary to the same session JSONL behind a compaction record instead of
  forking a `-compact` session: the session keeps its identity, the sidebar
  stops growing a fork chain, todos and titles survive, and resuming an old
  session no longer reloads the whole un-compacted context. The kernel gained
  an injected replay-boundary predicate (`load()` replays the last non-empty
  segment and exposes `segment_start`), the app opens sessions through
  `records.open_session()`, and one in-stream `DividerView` marks the cut in
  both the TUI and the desktop (which falls back to record-derived dividers for
  legacy snapshots). Usage totals stop double-counting compacted transcripts.

- **Read-before-write on the file tools.** A successful `read_file`
  fingerprints the file (mtime + size); `edit_file`/`write_file` refuse an
  existing file whose fingerprint is missing or stale — changed since the read
  by the user, a formatter or a shell command — with an error that says to read
  again, so `old_string` anchors come from content the model actually saw.
  A successful write refreshes the fingerprint (follow-up edits need no
  re-read) and creating a new file never needs one. `zenagent/tools/read_state.py`;
  prompt version 2026-11-07.1, tool budget 4800 → 5200 characters.

- **Project switching without a reload (desktop).** A switch replaces the
  cwd-bound `zen rpc` child in place: the shell stays mounted, the switch is a
  2px strip over the topbar, the previous transcript keeps painting until the
  new snapshot lands (and is cleared if that request fails, so the old chat can
  never pose as the new one), and the 2s status poll stands down while the
  switch owns the wire. The replacement pid is recorded before the handshake,
  so the stopped child's late exit event cannot end it. Mode, model and
  thinking move to `localStorage` (`prefs.ts`) and replay onto every new child:
  spawn keeps the compatible `--mode ask` default, then `restorePrefs` diffs the
  child's own status and replays only what differs, thinking last because a
  model switch may reset it. The login-shell environment is harvested once per
  app launch instead of once per spawn (measured 0.48s with a themed zsh here,
  up to the 3s timeout).

- **Four theme palettes with per-operation transcript hues (desktop).** Zen
  base, VS Code, GitHub and Tokyo Night, each with its own light and dark alias
  layer selected via `body[data-ds-theme]` while the mode attribute stays
  independent, so every palette flips sides with the existing theme presenter.
  Settings → Appearance gains a palette picker with per-side preview canvases,
  and tool rows now map each call to a family hue (think/read/search/exec/
  write/edit/task) drawn from the active palette's ramp, so a transcript scans
  by operation kind. Errors keep their restyling priority.

- **Project memory in the work rail (desktop).** A `memory` RPC lists,
  creates, updates and deletes the current project's `MemoryStore` entries, and
  the rail renders each note as Markdown, switches to a source editor on edit,
  and supports search plus delete confirmation. `/memory` opens the tab.

- **A redesigned ask card.** The question is the card's hero: the agent's
  context tag becomes a quiet line above it, the all-caps header strip becomes a
  small status line with progress dots, and the decision actions move to a
  footer bar (dismiss left, skip/submit right). Option rows get comfortable
  padding with a ring mark that fills on selection, and the list cap loosens so
  a typical option set never scrolls.

- **Taiji on-ramp in the composer.** The ☯ chip sits beside the mode chip but
  is not a fourth runtime mode: taiji is a session plus a mode default (spec
  D2/D5), not an autonomy level. Entering remembers the current session and
  mode, resumes the project's taiji session, defaults the mode to zen and opens
  the board; leaving restores both. The chip hides where the host never created
  a taiji session (a linked worktree).

### Changed

- **Workers run the host's own code.** `worker_command()` no longer prefers a
  `zen` found on `PATH`: that may be a different install speaking a different
  protocol (a uv-tool 0.8.1 answers `unknown type: hello` to the handshake), so
  a worker is spawned as `sys.executable -m zenagent rpc`. A worker must speak
  exactly its host's protocol, and now it does by construction.

- **The work rail opens on Files, and every tab closes.** A fresh open always
  lands on Files (re-adding its tab if it was closed) instead of restoring
  whichever tab was last active, and Review is a plain tab now — it has a close
  X and `closeTab()` honors it. Closing the last tab closes the rail instead of
  leaving an empty dock.

- **`zenagent/cli/rpc.py` became a package.** The 2069-line module split into
  `codec`/`server`/`cli` plus four domain mixins (`ops_files`, `ops_taiji`,
  `ops_session`, `ops_config`), each under the 800-line cap, with the package
  path re-exporting everything the eight test files import and patch targets
  following their code homes. The rpc allowlist entry is gone and `repl.py`
  tightened 1023 → 1017.

- **Blocking IO left the event loop.** Session, trace and telemetry writes run
  in a thread; every async-path git call in the taiji layer does too, which is
  what keeps the board responsive while workers churn.

- **Session writes are whole-line.** `_write_line` emits payload + newline in
  one call under a thread lock, so the loop thread's sync `append_meta` and the
  worker threads' async `append` can only interleave between lines — closing
  the torn-line window without an async-signature ripple.

- **Compaction wording.** The `notice.compacted` string drops "summary
  session" (zh: 摘要会话) because compaction no longer forks one.

- **One desktop boot path.** Project switches go through `openProject`, the
  switching state is derived rather than duplicated, and `appStore` no longer
  swallows errors in silent catches.

### Fixed

- **The taiji production transport never spawned at all.**
  `SubprocessTransport` kept its reader task in `self._pump`, shadowing the
  `_pump` method of the same class, so `start()` called `None` and every real
  spawn died with `'NoneType' object is not callable` — invisible to
  loopback-only tests. The attribute is now `_pump_task`, and a test drives the
  real transport over a real child process.

- **Auto-merge accepted a diff of unknowable size.** `diff_lines()` returns
  `-1` when git fails ("refuse rather than guess"), but `-1` passed the
  `> 200` line gate, so zen mode silently merged unbounded work when git could
  not measure it. The auto path now refuses negative sizes and
  `block_reason()` says so on the card.

- **Taiji turn and lifecycle races.** Kill cancels the in-flight turn instead
  of letting it finish; the base branch follows the actual checkout; worker
  prompts and the queued inbox survive a host crash; a message landing in the
  milestone-emit window rides the chained turn instead of spawning a parallel
  one; a resume failure is an error rather than a silent empty turn; `stop`
  fails a pending prompt instead of hanging; a worktree host takes no taiji
  lock; and kill/peek answer error frames instead of raising out of the read
  pump.

- **Quitting the desktop shell no longer leaves an empty session behind.**
  The exit teardown (`kill_all`) and the post-update restart (`relaunch_app`)
  SIGKILLed the `zen rpc` child, so its own shutdown path — the one that drops
  the session file a launch never wrote a message to — never ran, and every app
  open added one more `(empty)` row to the listings. Both paths now use the
  same graceful stop as `rpc_stop`: a `shutdown` request first, a short grace
  period, then a hard kill for a stuck child.

- **A project switch could show the previous project's chat, or be mistaken
  for a crash.** A failed transcript request resets instead of posing the old
  conversation as the new one, and the stopped child's exit event is matched by
  pid so the replacement is never declared dead.

- **Torn session lines.** `append_meta` wrote on the loop thread while message
  appends ran in a worker thread; both now share the lock and the whole-line
  write.

- **The REPL printed ✓ for a timed-out bash call.** `_EventPrinter` now runs
  every event through `TranscriptBuilder` and derives each tool line's mark
  from the settled card status (`✗ (timed_out)`, `✗ (interrupted)`), with
  `render.tool_result_line` growing an optional `status` parameter that leaves
  the old format byte-identical when absent.

- **macOS x86_64 updater assets were published under the wrong name.**
  `tauri-action` renames `ZenAgent.app.tar.gz` to `ZenAgent_x64.app.tar.gz` on
  the `x86_64-apple-darwin` leg (`x64`, not `x86_64`), while the fragment
  generator emitted the other spelling, so the app detected an update and the
  download 404'd. The generator now uses the same mapping.

- **A stale icon cache could stand a broken-image glyph in for the brand.**
  `AppMark` swaps to an inline SVG taiji in the surface's own ink when the
  bitmap fails to load; hero and sidebar brand both use it.

### Removed

- The read-only commit-lane graph and its helpers (`desktop/src/ui/rightbar/
  taijiGraph.ts`, `zenagent/app/taiji/snapshot.py`). The dispatch board renders
  the same git truth with actions attached, and the taiji rpc op is now `board`
  (`board`/`message`/`merge`/`kill`/`peek`) instead of `snapshot`.
- The `-compact` session fork. Compaction appends in place, so the sidebar no
  longer grows a fork chain per compaction and the summary is not a second
  session to resume.
- The 962-line `desktop/src/i18n/locale.ts` monolith (pure `messages.ts` plus a
  14-line store glue instead), and worker discovery through `which("zen")`.

### Internal

- `zenagent/cli/flags.py` declares the runtime flags once — `main.py` lost 128
  lines to the move; `zenagent/i18n` is untouched apart from the compaction
  string.
- Desktop `locale.ts` (962 lines) split into pure `messages.ts` data (parity
  tested in `node --test`) plus a 14-line store glue; taiji errors now cross the
  wire as codes and are rendered through the dictionaries. The desktop e2e
  harness moved into `e2e/harness.ts` (801 lines) and gained a visual spec.
- `docs/`: the taiji brief and design spec (D1–D7), the P0–P3 implementation
  plans and execution/review ledgers, and `docs/reviews/2026-11-08-architecture-review.md`
  with its P0/P1/P2 cleanup plan; the follow-up ledger closed three of its four
  items in this release.
- Architecture budget: post-taiji file growth is registered per source commit
  in `docs/architecture/allowlist.json` (the rpc split and the locale split paid
  their entries back).

## v0.9.1 — 2026-11-07

**The updater works end to end, and closing the window keeps the agent alive.**

### Fixed

- **The desktop update button could do nothing.** A banner restored from the
  cached check had no deferred download handle — the plugin's `check()` result
  lives only in the session that ran it — so clicking *Update* after a relaunch
  silently returned. `install()` now re-checks once (surfacing a real failure
  if that check fails) and then downloads.
- **macOS updates downloaded a 404.** `latest.json` pointed the two darwin
  entries at `ZenAgent.app.tar.gz` while the release assets carry
  architecture-suffixed names (`ZenAgent_aarch64.app.tar.gz`): the app
  detected the new version but the download failed. The live manifest was
  hot-fixed for v0.9.0 and the fragment generator now mirrors tauri-action's
  rename, so this cannot recur.

### Added

- **Closing the window goes to the background.** The zen runtime and its
  background tasks stay alive; the tray icon (or the macOS dock) brings the
  window back, and *Quit ZenAgent* in the tray menu is the only path that
  ends the runtime.

## v0.9.0 — 2026-11-07

**The architecture cleanup: same behavior, fewer copies, harder guards.**
Full audit in `docs/reviews/2026-11-07-architecture-review.md`, task-by-task
record in `docs/superpowers/plans/2026-11-07-architecture-cleanup.md`.

### Changed

- **One bootstrap for every frontend.** REPL, headless, the Textual TUI and
  the JSONL RPC server each carried their own broker → RuntimeOptions →
  `Runtime.bootstrap` ritual, and the copies had already drifted (only RPC
  forwarded `read_only`). `zenagent.app.bootstrap.prepare` is the single
  sequence now, pinned by tests that run all four modes.
- **Tool protocol lives in `zenagent/agent/protocol.py`** (`AgentTool`,
  `ToolContext`, `ToolResultAgent`) — tools, MCP, skills and extensions no
  longer import the whole loop for two dataclasses, and the loop's one
  deferred import is gone. `StreamOptions` moved to
  `zenagent/providers/stream_options.py` for the same reason.
- **The subagent runtime moved out of the task tool**: `tools/task.py` 854 →
  320 lines; process supervision, the watchdog and child construction now
  live in `zenagent/agent/subagents_runtime.py`.
- **Ask/subagent-observer handlers are per-Runtime slots**
  (`runtime.ask_handler`, `runtime.subagent_observer`) instead of module
  globals — two agents in one process can no longer race for the
  interactive surface.
- **Usage aggregation, slash-command completion and the root package facade**
  each collapsed to one source (`views.usage_total`, the live registry,
  `from zenagent import Agent, agent_loop`).

### Added

- **RPC protocol version handshake**: clients send `hello`, the server
  answers `protocol_version`; a mismatch reaches the desktop diagnostics
  card instead of silently mis-rendering. `tests/test_rpc_contract.py` pins
  request kinds and the hello frame across Python and TypeScript.
- **LOC budget gate** (`scripts/check_architecture.py` +
  `docs/architecture/allowlist.json`): new source files cap at 800 lines,
  legacy giants are allowlisted and may only shrink; wired into CI and the
  release check.
- **Explicit `kind` discriminator on tool views** — the desktop no longer
  guesses view types from field shapes.

### Desktop

- **Composer @ file mentions with token boxes** — type `@` to fuzzy-search
  workspace files, attached as visual tokens instead of raw paths, with
  deterministic `fuzzy`/`mentions` stores under unit test.
- **Skills join the composer slash menu**, and the desktop gains settings
  pages for MCP servers and skills (layered global/project config with
  0600-private writes, API keys stored without echo) plus project state
  relocation with collision refusal.
- **New app icon**: a geometric black-and-white taiji drawn
  programmatically (no more AI-generated artwork, no watermark), rendered
  at 4× and regenerated across every Tauri platform size.

### Fixed

- **Desktop: strict CSP** replaces `"csp": null`; the login-shell
  environment harvest now times out after 3s instead of hanging every
  connect on a broken shell profile; streaming chat updates locate the
  assistant node from the tail instead of scanning the whole transcript
  per delta.
- **Providers share one `httpx.AsyncClient`** (`get_shared_async_client`)
  — a fresh TLS handshake per streaming call was the review's measured
  throughput friction; large `read_file`s run off the event loop.
- **The crash-log excepthook is installed at CLI startup** — `crash.py`
  existed, was tested, and was never wired to anything.

## v0.8.4 — 2026-11-06

**The macOS bundle opens, and the update manifest can actually be built.**

### Fixed

- **Gatekeeper no longer calls the macOS app "damaged".** The bundle shipped
  with no signature of its own: the main executable carried only its linker
  signature, which claims a `CodeResources` seal that never existed. Tauri now
  signs the bundle ad-hoc (`signingIdentity: "-"`). It also sets
  `hardenedRuntime: false`, because a hardened runtime refuses to `dlopen` the
  `libpython` that the frozen sidecar unpacks at launch — a signed sidecar that
  cannot start is worse than the "unidentified developer" prompt it replaced.
  macOS users still have to right-click → *Open* once (or clear the quarantine
  flag); only notarization removes that, and it needs a paid certificate.
- **`latest.json` was never published.** Each leg wrote its fragment to the
  same `fragment.json`, and the merge step flattened six artifacts into one
  directory — so five platforms overwrote each other and the aggregation job
  aborted on its six-platform assertion. Each leg now writes
  `fragment-<target>.json`.

## v0.8.3 — 2026-11-06

**The desktop app became installable: six bundles (macOS, Windows, Linux ×
x86_64/arm64), each carrying its own frozen `zen` runtime, with signed in-app
updates. The right rail grew into a work panel, the model can ask structured
questions mid-run, and long transcripts stream in a bounded window.**

### Added

- **Downloadable desktop builds.** `.github/workflows/desktop-release.yml`
  freezes the CLI with PyInstaller on each platform's own architecture and
  bundles it as a Tauri sidecar (`zen-<triple>`), then publishes `.dmg`,
  NSIS `.exe`, `.AppImage` and `.deb` on the GitHub Release for a `v*` tag.
  `scripts/build-sidecar.py` smoke-tests the frozen binary by running
  `zen rpc` with no provider key: reaching `missing API key for <model>`
  proves `catalog.yaml` and the prompt blocks survived packing, which
  `--version` alone does not.
- **The shell runs its bundled runtime first.** `resolve_bin` now looks beside
  its own executable before any PATH lookup, so an installed app never
  silently borrows a different `zen`.
- **A "no runtime" screen instead of a spawn error.** `rpc_start` returns a
  structured `runtime_missing` reason and the exit screen shows the resolved
  path, the OS error and a copy-diagnostics button.
- **In-app updates** (`tauri-plugin-updater`), with the same politeness as the
  TUI notice: cached for an hour, silent on failure, one notice per version,
  switchable in Settings (and by `ZENAGENT_NO_UPDATE_CHECK`). Installing is
  blocked while a turn runs or an approval waits, since it restarts the app.
- **The model can ask questions mid-run.** A new `ask` round-trip beside
  approvals: an `ask_request` event carries the questions, the client answers
  with `{"type": "ask", "request_id", "answers"}`, and the server separates
  picked labels from free-form text into `selected`/`custom` so the tool sees
  both. The desktop renders it as a composer takeover card with per-request
  drafts, and drops the card when the run is cancelled.
- **A work panel instead of a single right rail**: rendered review diffs, a
  read-only workspace file viewer, worktree switching, and a task's subagent
  transcript. The new `zenagent/app/workspace.py` keeps every path scoped to
  the project root and degrades to a small error rather than raising into the
  RPC loop.
- **A todo checklist above the composer**: the status phases flatten into one
  progress header with the current step, expanding into the full list.
- **Conversation settings**: thinking visibility and folding, the context
  readout, and Enter-to-send.

### Fixed

- **File browsing works on Python 3.11 and 3.12 again.** The workspace listing
  used `Path.is_dir(follow_symlinks=...)`, which only exists on 3.13+; it now
  inspects `lstat` itself, so a symlinked directory still reads as a file
  without leaving the workspace.
- **Updater fragments point at the file the updater downloads.** Tauri v2
  publishes the `.app.tar.gz` on macOS but the `.AppImage` and the NSIS
  `-setup.exe` themselves on Linux and Windows; the fragment script looked for
  tar/zip wrappers and exited 3 on four of six legs.

### Changed

- **New logo.** A single yin-yang mark (`assets/logo.png`, cropped to
  `desktop/app-icon.png`) replaces the old icon set; every platform icon is
  regenerated from it with `tauri icon`.
- **Long transcripts stream smoothly.** The chat mounted every row and
  re-rendered all of them on each delta; it now mounts a trailing window (15
  rows on the first commit, 60 steady state, +40 per reveal) with viewport
  anchoring, and grows when the reader scrolls to the top. The minimap spans
  the whole loaded session.

## v0.8.1 — 2026-11-06

**Architecture review follow-through: a truncated tool call can no longer be
executed, subagents answer to the same permission gate as their parent, and the
harness got the layer it was missing — `zenagent/app/` — with tests that keep
the layering and the documentation honest.**

### Fixed

- **A killed command no longer reads as a clean run.** `bash` keeps `is_error`
  false for a non-zero exit, a timeout and an abort — that is the model's
  contract (command failure is information) — but the tool card settled as
  `ok` for all of them, so `exit code: -9 … [timed out after 120s; process
  group killed]` drew the same green dot as a clean run and the detail only
  showed up when expanded. `views.settle_tool_status()` now derives the
  *presentation* status from the result details: `timed_out` when the deadline
  fired, `interrupted` when the call was stopped mid-flight (an abort, or a
  signal from outside — both leave a negative exit code), `error` for a real
  tool error, `ok` otherwise, so `grep` exiting 1 still reads as an ordinary
  result. The live builder and history replay (via the stored `tool_end`
  record) share it, and both frontends render it: the TUI card labels and tints
  a timed-out command as failed, and the desktop row says "Timed out" instead
  of showing the check mark.
- **An unused launch leaves no session file behind.** Bootstrap writes the
  session header and the starting `mode` record eagerly, so every `zen` launch
  put an `(empty)` row in the listings even when nothing was said. `Runtime`
  now remembers which session files this process created and `close()` removes
  the ones no message ever landed in — a launch that is opened and closed, one
  that only changed the permission mode, and one whose run was interrupted
  before the first message was persisted. Abandoned files count too: starting
  fresh and then switching to another session does not orphan the first. Empty
  files are unlinked rather than moved to `.trash/` (trashing would keep the
  junk), a resumed file is never removed even when it is empty, and the TUI's
  exit summary says "session not saved" instead of printing a path that is
  about to disappear.

- **Truncated tool calls are no longer executed.** Both adapters could report a
  finished `tool_use` turn whose arguments were cut off, which made the loop's
  "never execute a truncated call" guard unreachable for them. Google now keeps
  a `MAX_TOKENS` `length` verdict even when a `functionCall` arrived, and the
  Responses adapter treats OpenAI's real `response.incomplete` event (and the
  `status: "incomplete"` some compatible servers send on `response.completed`)
  as truncation, so the model gets `is_error` results for the partial calls
  instead of the agent running them.
- **Subagents go through the permission gate.** `task` built its child `Agent`
  without a `before_tool_call`, so in zen mode a child saw every tool with no
  policy: `tool_deny` patterns, the catastrophic-command check and
  `--read-only` never applied inside a subagent. The parent's gate is now passed
  into `build_task_tool`, and `--read-only` is honoured by every frontend's gate
  (only the RPC used to forward it) — an explicit `/mode` still lifts it.
- **`zen -p` sessions keep tool durations and diffs.** `tool_end` records were
  written by the TUI's chat controller, so a headless session was missing them;
  the runtime's own listener writes them now, once per call, for every frontend.
- **`zen doctor --report` lives with the doctor checks** (`zenagent/cli/doctor.py`);
  `zenagent/crash.py` writes crash logs and no longer imports the CLI.

### Added

- **The RPC ships the whole status snapshot.** `status` carries the complete
  `RunStatus` (`status` key, nested context/pending/jobs/subagents included)
  next to the flat keys it always had; additions reach clients on the commit
  that makes them instead of waiting for someone to remember the field list.
- **Three gates that keep the architecture true**: `tests/test_layering.py`
  (imports point downward; `app/` imports neither `zenagent.cli` nor a UI
  library — it caught a real `app → cli` import), `tests/test_docs_paths.py`
  (every `zenagent/*.py` a reference doc cites must exist — it caught a stale
  `providers/retry.py`), and `tests/test_app_records.py` for the record
  vocabulary.

### Changed

- **One owner for the session record vocabulary** (`zenagent/app/records.py`:
  type constants, builders, predicates, `keep_for_rewrite`). The kernel's
  `carry_records`/`fork_at`/`rewrite` now require a `keep` predicate and know no
  record kind — only the structural rule that a record carrying a `call_id`
  follows the calls that still exist — so adding a record type no longer means
  editing the kernel.
- **`zenagent/app/` is documented as the application layer**: `architecture.md`
  draws it, `file-map.md` gains the table, `tools-internals.md` describes the
  real `task` contract (async dispatch, inherited toolset, child transcripts,
  the parent gate), and `contracts.md` drops three stale claims (the
  tool-execution `try/except`, the missing `pending` stop reason, `--resume`
  never writing).
- **Entropy reduction, no behaviour change**: tool results and truncation come
  from `zenagent/tools/_result.py` (nine `_text` and three `_clip` copies
  collapsed into one helper with one notice), the loop guard moved to
  `zenagent/agent/guard.py`, tool execution to `zenagent/agent/tool_exec.py`
  (`agent/loop.py` 815 → 538 lines), and every frontend builds its policy gate +
  broker through `zenagent/app/permissions.py::build_broker_for`.


## v0.8.0 — 2026-11-06

**Frontend alignment: RPC and the REPL stop dropping capabilities the other
frontends already had, and headless `-p` stops assembling a second-class agent.**

### Fixed

- **Clicking the transcript while it streams no longer kills the TUI.** With
  `ALLOW_SELECT` on, a MouseDown/MouseMove that landed on a Markdown block
  during a rebuild died in Textual's `Screen._forward_event`
  (`AttributeError: 'NoneType' object has no attribute 'region'`) and took the
  app down. `Markdown.update` removes every block before mounting the
  replacements inside one `batch_update`, so the compositor keeps answering hit
  tests with the removed `MarkdownParagraph` (its `parent` is already `None`)
  for one event-loop turn. `ZenAgentApp.on_event` now drops pointer events whose
  target is detached — there is nothing to click — and `test_tui_selection.py`
  pins the window.
- **Streaming answers append instead of rebuilding the document.** Every text
  delta called `Markdown.update`, which re-parsed the whole answer (in an
  executor) and re-mounted every block: O(document) per delta, and the window
  the crash above lives in. The transcript's assistant widget is now a
  `StreamingMarkdown` (`zenagent/cli/tui/widgets/markdown_stream.py`) that uses
  Textual's incremental `Markdown.append`: only the uncommitted tail is parsed
  and the last block is updated in place, so the paragraph (and an open code
  fence) the user is looking at keeps its widget. One pump renders the newest
  text, so a burst of deltas collapses into one append, and a canonical rewrite
  (retry, session switch, provider-corrected text) falls back to a full update.
  Text that arrives before the widget finished mounting waits for the mount
  instead of being dropped, `tests/test_tui_markdown_stream.py` pins the append,
  the rewrite, the coalescing, a streamed fence and the pre-mount case.
- **RPC starts without `--mode`.** `zen rpc` (the documented invocation) used to
  crash at startup with `unknown mode: None`; the mode is now resolved like the
  other frontends (`--mode`, then `--read-only`→plan, then `--yes`→zen),
  `[tools]`/`[safety]` and the guard flags reach the permission gate, and
  `--mode`/`--thinking` are argparse choices (invalid values exit 2 instead of
  tracebacking).
- **RPC reports turn failures.** `prompt` results were always `ok:true`; a
  provider failure now returns `ok:false` plus the `error` text, and `text`
  falls back to the final assistant message when a provider publishes no
  deltas.
- **REPL honours the budget flags.** `--max-turns`/`--max-cost`/`--retries` were
  accepted by argparse and dropped in the REPL branch; they are now forwarded
  to `RuntimeOptions` like the TUI's. A failed turn also prints the provider
  error and any drained `ChatController` notices instead of ending on a
  neutral status line.
- **Headless `-p` matches the Runtime fronts.** Project `memory`/`memory_write`
  tools and the `## Project memory` prompt block, `ToolRegistry`
  `hidden`/`default_inactive` filtering, and the run's `finally` now releases
  cached LSP clients and background bash jobs (previously left to process exit).
- **`-p` and `--list-sessions` no longer silently ignore each other**: the
  combination is rejected with exit 1 instead of printing the session list and
  dropping the prompt.
- **A typo'd `--image` path fails before assembly.** The one-shot run used to
  check it after the Runtime was built, so the refused run left an empty session
  file behind for `--list-sessions` to render as `(empty)`. Content and vision
  checks still need the model, so they stay where they were.
- **`zen evals` no longer ImportErrors.** `scripts/eval.py` imported
  `_api_key_for`/`session_id_for` from the CLI module that the assembly
  delegation emptied; it reads them from `zenagent.app.support` now, which is
  where the Runtime reads them too.

### Added

- **RPC event and status richness.** Events carry bounded `message`/
  `new_messages` projections, tool `details` and the assistant `error`; `status`
  carries the TUI's reducer fields (thinking, context used/window, cache hit
  ratio, todos, pending lanes, jobs, subagents, subagent spend and tokens);
  `command` results carry `target` and `/lang` applies server-side.
- **RPC images and runtime flags.** `prompt` accepts `images: [path, ...]`
  (vision-checked, same loader as `--image`); `--no-templates`,
  `--no-auto-compact` and `--extension` are plumbed into `RuntimeOptions` like
  the other frontends.
- **RPC snapshot verbs for embedders.** `transcript`, `models` and `commands`
  return what the TUI reads in-process: the reducer's view models plus the
  pending notices (the baseline a GUI applies live events on after a resume or
  a session switch), the catalog behind the model picker, and the slash-command
  catalog with descriptions. Purely additive to the v1 message shape;
  `ChatController.notices_snapshot` exposes the queue without draining it.
- **Session side-channel records.** Session files gain dsh-style auxiliary
  records between the message lines (top-level objects with a `type` and no
  `role`): a `session` header on every new file (id/createdAt/cwd/app
  version, `derivedFrom` for fork/undo/compact/shake copies), `run_start`/
  `run_end` per run (termination reason, request count, duration, terminal
  error detail — previously an aborted run just stopped mid-file), `retry`
  records for transient provider failures that message-level retry swallowed
  invisibly, and `mode` records for bootstrap mode and `/mode` switches.
  `Session.load` collects them into `records`/`header` without warnings;
  export/usage/listing consumers are untouched, and record writes are
  best-effort (`append_meta` swallows I/O errors) so observability can never
  kill a run.
- **Session files reconstruct the GUI, not just the conversation.** View snapshots
  now carry stable `v{n}` ids and the assistant's stored timestamp/model/provider/
  usage/duration; `tool_end` records keep tool durations and bounded details
  (including diffs) across resume and rewrite/fork/undo; `compaction` records
  expose a single divider through `transcript.compactions`; user messages
  delivered by steering carry `"steering": true`; and `session list` reports
  `created_at`, `updated_at`, `model` and `derived_from`.

### Changed

- **Headless `-p` is assembled by the Runtime.** `run_headless` no longer builds
  its own agent: it validates the image paths, constructs `RuntimeOptions` and
  calls `Runtime.bootstrap`, keeping only the output contract (`-p` text,
  `--json`, auto-compaction, exit code) and a guarded `runtime.close()`. The
  parallel `_build_agent` path (~330 lines) is gone, so session side-channel
  records, journal/backups, the job-manager refcount, `hidden`/
  `default_inactive` tool filtering and the guard policy now come from the same
  assembly as the TUI/REPL/RPC. The ~40 tests that pinned `_build_agent` moved
  to a pass-through `cli_main._bootstrap` seam, so they still assert against the
  real Runtime; `tests/test_headless_parity.py` pins the option set the `-p`
  front is allowed to differ in.
- **The test gate is deterministic.** `tests/test_tools_github.py`'s fake `gh`
  now uses `sys.executable` instead of a bare `python` (absent on machines with
  only `python3`), and a committed RUF059 in `tests/test_repl_logic.py` no
  longer fails `scripts/check.sh` at `HEAD`.
- **Review dispatch contract (prompt version 2026-11-05.1).** `tool.task` and
  the tool policy now tell the parent to hand reviewers the implementer's
  test results and never let a review run suites itself, and to split diffs
  over ~600 lines into per-file-group reviews whose findings the parent
  merges. Evidence: a reviewer faithfully running `cargo test` + `vitest`
  per the old template was cut by the 900s watchdog at 1.9M tokens; the same
  review without test runs finished. Verified-by-reading stays the
  reviewer's job; verified-by-running belongs to the implementer and the
  parent's join gate. Prompt goldens regenerated; no runtime behavior change.
- **`release-check.sh` gates ruff.** Style errors can no longer ride a
  release tag into CI red — the 0.7.9 CI failures were exactly this gap
  (lint errors shipped in the tagged tree while the publish gate passed).

## v0.7.9 — 2026-11-04

**Subagents go async: parallel background children with a worker contract.**
Spec: `docs/superpowers/specs/2026-11-04-async-parallel-subagents-design.md`;
plan: `docs/superpowers/plans/2026-11-04-async-parallel-subagents.md`.

### Added

- **Async dispatch.** `task` gains `async: true` (mirrors `bash async`): the
  call returns a `task_N` id at once and the child runs as a background
  coroutine; `wait` collects the full envelope later. Dispatch freezes the
  child's toolset/mode/model; the child is pinned to its own transcript
  store, so compaction/undo/fork/clear never interrupt it (process-level
  lifetime, like bash jobs). ESC only affects synchronous children.
- **Per-dispatch `model`** (`id` or `provider/id`; an ambiguous bare id
  errors listing the qualified forms; missing API key fails fast naming the
  env var). Known limitation: `files_touched` sees write/edit calls only —
  writes through bash are invisible to the manifest.
- **Worker contract.** Envelopes now carry `files_touched` (extracted from
  the child's own write/edit calls, not self-reported); the child prompt
  adds file-scope discipline, a changed-code test requirement and ~10-turn
  checkpoints. Dispatch guidance: parallel workers own disjoint files; the
  parent re-runs the full suite after collecting them (one worker's green is
  invalidated by its siblings' edits).
- **`wait` collects tasks** (`task_N` ids), forwarding `subagent_cost`/
  `subagent_tokens` so background spend lands in the HUD and telemetry.

### Fixed

- Background children showed as `interrupted` in the sidebar for their whole
  run; they now show `running` (the TaskManager's in-flight set is the
  source of truth) and their spend is counted when `wait` collects them.

### Changed

- Prompt version 2026-11-04.1: worker contract in `task_child_system`,
  async/model/join-verify guidance in `tool.task` and `tool_policy`,
  task-id collection in `tool.wait`.
- `TOOL_TOTAL_BUDGET_CHARS` 4400 → 4800 (two tools gained real semantics).

## v0.7.8 — 2026-11-04

**Subagents grow up: the child mirrors the parent's capability, and runaway
runs stop burning tokens for nothing.** Motivated by a session-log audit
(12 dispatched runs, 67% failed; 95% of all subagent tokens evaporated in
no-output runs).

### Added

- **Mode-following child toolset.** The child's tool ceiling is now the
  parent's current permission mode: in zen it sees the parent's active tools
  (live-resolved per dispatch, MCP and `read_skill` included) minus a small
  denylist (`task`, `ask`, `wait`, `todo`, `rewind`, `memory*`, `checkpoint*`);
  every other mode stays read-only. The hardcoded six-tool allowlist is gone.
- **`[task].timeout_s`** (default 900, `0` disables): a wall-clock watchdog
  aborts a runaway child child-side; the envelope reports
  `status="truncated" reason="timeout"`.
- **`[task].max_cost`**: a per-run spend cap for children, overriding the
  session's `--max-cost` when set (envelope `reason="max_cost"`).
- **Checkpoint discipline** in the child system prompt: post a short findings
  checkpoint every ~10 turns, so a budget-cut run still returns usable output;
  changed code must be tested and the results included.

### Changed

- **Partial-output rescue.** When a child is cut off before its final message,
  the envelope now carries the newest earlier assistant text (usually the
  checkpoint) instead of `(no output)`.
- **Dispatch checklist** in the parent-facing `task` description and tool
  policy: confirm referenced files exist, precompute artifacts the child
  cannot produce (write a diff to a file, pass the path), state the output
  contract. Prompt version bumped to 2026-11-03.1.
- **`read_file` pages widened**: default 400 → 1000 lines, hard cap
  2000 → 5000 — page size trades cheap context for the scarcest budget (turns).

## v0.7.7 — 2026-11-03

- Refactor: `ZenAgentApp` (TUI) split from 1,903 lines into per-concern mixins
  (`cli/tui/app_parts/`), picker flows (`cli/tui/screens/`), a `SidebarResize`
  state object, and a guarded `SCREEN_OPENERS` registry; `ChatController`
  sheds three state objects (`PendingQueue`, `Attachments`, `SubagentTracker`)
  and `Runtime` its metrics (`MetricsSession`). No behavior change; the full
  suite (2,054 tests) and every doc guard stay green. `app.py`:
  1,903 → 715 lines.
## v0.7.6 — 2026-11-03

**`/memory` becomes a manager for the project memory library.**

### Added

- **`/memory` command** (TUI panel + REPL text forms, one shared command
  layer). Bare `/memory` opens the project-memory panel in the TUI
  (`a` add · `e` edit · `x` delete with confirm · `esc` close; every action
  re-reads the store, so notes the model writes underneath stay visible).
  The REPL renders the same intents as text: bare `/memory` prints the
  index, `/memory <id>` prints one entry in full, `/memory rm <id>` deletes,
  and `/memory add [title]` / `/memory edit <id>` hand a `title:`+body draft
  to `$VISUAL`/`$EDITOR` (no editor configured → a clear message, nothing
  written). All UI writes go through `MemoryStore` with `source="ui"` and a
  journal entry — the model's `memory` tools see the same files.
- **`split_title_body`** in the memory kernel: `title: X\n\nbody` parses to
  `(X, body)`; text without a leading title line stays all body and the
  store coerces the title to `(untitled)` — never a crash.
- Slash-command completion entry (`/memory`) and `zenagent.cli.editor`
  (`run_editor`) for line-based frontends.

## v0.7.5 — 2026-11-03

**Three permission modes: `plan` / `ask` / `zen` — `full` is gone.**

### Removed

- **`full` mode is gone; `zen` replaces it.** The mode vocabulary is now
  `plan / ask / zen`: plan is read-only, ask confirms every write/execute
  (risk tiers included), and zen runs everything without asking — destructive
  commands (`git reset --hard`, `sudo …`), protected credential paths and
  writes outside the workspace included, headless runs too. The old `full`
  ("ordinary work automatic, risky actions still confirm") sat between ask and
  zen with a semantics that was hard to explain and backed by best-effort
  shell heuristics; if you want "ask but quieter", stay in `ask` and relax
  individual tiers via `--allow-*` flags or the `[safety]` config.
  `--mode full` is now an unknown-mode error; `/mode full` in a session
  reports the same.

### Changed

- **`--yes` now maps to `zen`** (it used to map to `full`). Headless scripts
  keep working, but note the widened meaning: destructive commands and
  outside/protected writes that headless `--yes` runs used to refuse now
  execute. The system prompt in zen tells the model to act instead of asking
  permission, and `/plan-review` approval switches to `zen` (was `full`).

## v0.7.4 — 2026-11-02

**17 providers out of the box: every mainstream API, no new adapter code.**

### Added

- **14 more providers in the packaged catalog** (3 → 17 providers, 8 → 229
  models), synced from `@mariozechner/pi-ai@0.73.1`: `openai`, `zai`, `kimi`,
  `moonshotai` / `moonshotai-cn`, `minimax` / `minimax-cn`, `google`, `xai`,
  `xiaomi` plus its three token-plan endpoints, and `openrouter`. Overseas and
  China endpoints are separate provider ids, so a key that only reaches one of
  them still works; `moonshotai` and `moonshotai-cn` share `MOONSHOT_API_KEY`.
- **Not one line of adapter code.** Every added provider speaks one of the four
  protocols already registered, which is why this release is catalog data only:
  `openai-responses` for `openai`, `anthropic-messages` for `kimi`, `minimax`,
  `minimax-cn` and `xiaomi` (their base URLs deliberately omit `/v1` — the
  adapter adds it), `google-generative-ai` for `google`, and
  `openai-completions` for the rest. `docs/internals/providers.md` now says how
  to tell a catalog-only addition from one that needs an adapter.
- **OpenRouter with 82 curated models** rather than all 275: the vendors we
  mirror directly, newest generation only, and no colon-suffixed variants —
  the catalog tokenizer splits keys on `:`, so an id like
  `anthropic/claude-3.7-sonnet:thinking` cannot be expressed at all.

### Fixed

- **`zen doctor` no longer fails on keys you never configured.** With 17
  providers, treating every absent key as a failure made a fresh install exit 1
  (it reported 10/10 passed before this release). A missing key now prints `--`
  and still names the env var, without failing the run; a key that is present
  but broken still fails.
- Cost values from the sync are rounded to 10 significant digits:
  pi-ai's JSON floats arrive as `0.09999999999999999`, which would otherwise
  show up as noise in the catalog and the UI. The finest real price carried
  (`0.0028`) is unaffected.

### Tests

- `tests/test_catalog_pi_ai.py` pins the expansion: per-provider adapter and
  model count, every model on a registered adapter, no colon ids, the
  hand-tuned `zai-coding-cn` compat surviving a re-sync, and anthropic-style
  base URLs free of `/v1`. Each guard was mutation-tested (inject a colon id, a
  `/v1` suffix, a clobbered compat flag, an unregistered adapter, a dropped
  model) to prove it is not vacuous.
- Two existing tests hard-coded the catalog's size and now derive it from
  `load_catalog()`, so adding providers does not break them.

## v0.7.3 — 2026-11-02

**The README became a landing page, and the project got a license.**

### Changed

- **`README.md` is a landing page now, not a manual** (377 → 109 lines): install and
  a first run, why this exists, a feature table, and contributing — nothing else.
  Everything reference-grade moved into `docs/`, which is where the manual lives:
  the 47-command table is now `docs/guide/commands.md`, the test/release flow is
  `docs/development.md`, and `docs/guide/config.md` finally documents the `[task]`
  subagent budget section. A Chinese translation ships as `README.zh-CN.md`; the two
  link to each other, and both use absolute URLs because PyPI renders `README.md`
  verbatim as the project page.
- **Docs gaps filled while moving:** `[task]` (`max_turns`, transcript retention) was
  only ever described in plan documents, and the `memory` / `memory_write` tools —
  shipped in 0.7.0 — were missing from the tool table. Both are documented now.
- **The README's Python claim is pinned to the package**: it said "Requires Python
  3.15+" while `requires-python` is `>=3.11`, and that wrong floor reached PyPI.

### Added

- **MIT license** (`LICENSE`, plus PEP 639 `license = "MIT"` and `license-files` in
  `pyproject.toml`), so the metadata and the PyPI sidebar agree.
- **Two guard tests** keep the split from collapsing again: `tests/test_readme.py`
  (≤130 lines, exactly four sections, no relative links, links resolve, Python floor
  matches `pyproject.toml`) and `tests/test_docs_commands.py` (every registered
  `_command` has a row in `docs/guide/commands.md`, and the README's command count is
  the real one).

### Fixed

- `pyproject.toml`'s `Changelog` URL pointed at the raw commit list instead of
  `CHANGELOG.md`.

## v0.7.2 — 2026-11-02

### Changed

- **The default subagent turn budget is 300, not 30**
  (`zenagent/config.py::DEFAULT_TASK_MAX_TURNS`). Long read-only
  investigations — sweeping a repo, cross-checking a dozen files — were
  running out of turns and coming back `[cut]` (`status="truncated"`,
  `reason="max_turns"`) before they could report. 300 leaves room for them while
  the parent run keeps its own 100-turn cap (`_MAX_TURNS`). `[task].max_turns`
  still overrides it, and the transcript/cost/40 KB-result budgets are
  unchanged, so a wider turn budget does not widen any other one.

## v0.7.1 — 2026-11-02

### Changed

- **Drag-to-select is back on** (`zenagent/cli/tui/app.py::ALLOW_SELECT`): dragging
  over the transcript selects text, and `ctrl+c` copies the selection instead of
  clearing the draft (no selection still clears it — the same split omp gives
  `tui.input.copy`). It had been switched off after a Textual 8.2
  `Screen._forward_event` crash on Markdown blocks; that crash does not reproduce
  on the pinned 8.2.8, and `tests/test_tui_selection.py` pins drag, the `ctrl+c`
  split and dragging during streaming so it cannot come back silently.

### Added

- **`/urls`, `/copy <n>`, `/open <n>`** (`zenagent/app/links.py`): read links out
  of the transcript verbatim. The rendered transcript clips long tokens (a URL
  inside a code block loses everything past the right edge) and markdown-it
  rewrites hrefs before opening them (`%3A%2F%2F` → `://`), so the commands
  parse the raw markdown text instead: `/urls` numbers the links of the last
  answer, `/copy <n>` puts link *n* on the clipboard byte-for-byte, `/open <n>`
  hands it to the default browser. `/copy` keeps its old meanings — no argument
  copies the last answer, a non-numeric argument copies that literal text.

## v0.7.0 — 2026-11-02

**Project memory: durable per-project notes the agent can read and write.**

### Added

- **`memory` / `memory_write` tools** (`zenagent/tools/memory.py`): the model
  can now store durable project knowledge — decisions and their WHY, durable
  conventions, recurring pitfalls — as structured notes. `memory` (read tier)
  reads one entry or searches by keyword; `memory_write` (write tier) adds,
  updates or deletes entries. Entry ids are 4-hex and validated, so a crafted
  id cannot escape `.zenagent/memory/`.
- **Storage layout** (`zenagent/agent/memory_store.py`): one entry per file
  under `<project-root>/.zenagent/memory/entries/<id>.md` (minimal
  frontmatter + free markdown, `cat`/`grep`/git-diff friendly) plus an
  append-only `journal.jsonl` recording every change (ts/op/id/title/reason/
  session). Commit the directory to share memory with the team, gitignore it
  to keep it local — zenagent does not decide for you. Hand-edited files
  degrade gracefully; non-addressable files never reach the prompt.
- **System prompt index** (new `memory_index` block): one `- <id> <title>`
  line per entry, newest first, capped at 64 with a pointer to
  `memory search` beyond the cap. Empty library → the block disappears
  entirely; entry bodies never enter the prompt, so the prompt budget stays
  constant as the library grows. `PROMPT_VERSION` bumped to `2026-11-02.1`.
- `/memory`, M2 async turn-end summarization and M3 command surfaces are
  planned follow-ups (spec:
  `docs/superpowers/specs/2026-11-02-project-memory-design.md`).

## v0.6.6 — 2026-11-02

**写/改文件工具卡默认预览 diff：折叠态显示 5 行变更，展开看完整 diff。**

### Added

- **写/改文件卡默认带 diff 预览**（`zenagent/cli/tui/widgets/tool_card.py`）：
  `write_file` / `edit_file` 卡片折叠态即渲染前 5 行变更（`+`/`-` 着色、超宽行
  按终端单元格裁剪，其余行以 `… N more diff lines` 收口），不再只显示一句
  `edited x.py: replaced 1 occurrence`；`enter` / 点击展开完整结果与完整 diff。
  新增 `MAX_DIFF_PREVIEW_LINES`，中英双语文案与 `docs/guide/tui.md` 同步。
- **补齐卡片 diff 数据链路**（`zenagent/app/views.py`）：`tool_execution_end`
  把 `result.details["diff"]` 写入 `ToolCallView.diff`。该字段此前从未被赋值，
  所以卡片即使展开也看不到 diff。
- **测试**：默认预览、5 行上限与折叠计数、展开全量 diff、仅 write/edit 预览、
  超宽行裁剪、结算后才拿到 diff，以及 view builder 的 diff 接线。历史回放没有
  `details`（diff 不落盘），历史中的写/改卡仍保持单行。

## v0.6.5 — 2026-11-02

**子代理预算可配置：`[task]` 配置段、截断原因回传、转录截断可见。**

### Added

- **`[task]` 配置段**（`zenagent/config.py`，与 `[safety]`/`[backup]` 一样仅全局层生效）：
  `max_turns`（默认 30，替换原先硬编码的 12）、`keep_transcripts`（64）、
  `max_transcript_bytes`（32 MiB）、`max_transcript_file_bytes`（8 MiB）。
  统一在 `Runtime.bootstrap` 读取并注入 `task` 工具，TUI / REPL / RPC 同时生效；
  README 补充配置示例。
- **截断 envelope 自带原因**（`zenagent/tools/task.py`）：`status="truncated"` 现在带
  `reason="max_turns|max_cost"` 与 `turns="N"`，并追加 partial-output 说明，父模型不再
  自己脑补成「上下文撑爆」；子代理 system prompt 会声明轮数预算。
- **TUI 标出被截断的转录**：`SubagentView.transcript_truncated` 来自落盘的
  `SubagentMeta.truncated`，子代理横幅显示「转录已截断」、侧栏行显示「［截］」，
  不再静默变短（中英双语）。

### Fixed

- `SubagentStore._prune` 不再可能删掉刚写完的最新转录：`max_transcript_bytes` 与
  `max_transcript_file_bytes` 做跨字段校验（总预算至少容纳一份转录），prune 永远保留
  最新一份。
- `zenagent rpc` 忽略 `[task]` 的问题随 0.6.4 的 Runtime 装配一并消失（RPC 现在经
  `Runtime.bootstrap`，与 TUI/REPL 共用同一处接线）。

## v0.6.4 — 2026-11-02

**前端对齐：REPL / RPC 与 TUI 共享同一套 app 层，RPC 协议升级到 v2。**

### Added

- **RPC 协议 v2**（`zenagent/cli/rpc.py`）：新增 `steer` / `tools` / `model` /
  `mode` / `usage` / `approval` / `session` / `command` 请求；`zen rpc` 在
  `Runtime` 上启动，因此会话持久化、MCP、skills、扩展、审批与 TUI/REPL 一致。
  `session` 支持 current/list/new/fork/resume/import/undo/delete/compact/retry/export。
- **交互式审批回传**：`approval_request` 事件 + `approval` 响应组成往返，超时按拒绝；
  不再只能 `--yes` 全放行或全拒绝。
- **事件补字段**：`args`（JSON 文本）、`result_text`、`duration_ms`、`tool_stats`
  进入 RPC 事件，编辑器可以渲染工具参数与结果；所有文本字段 4000 字符有界。
- **REPL 获得 TUI 的全部命令与工具**：REPL 改由 `Runtime` 装配、共享
  `CommandRegistry` 分发、`ChatController` 驱动运行；补上 `/context` `/export`
  `/plan-review` `/usage`，工具集补上 `checkpoint`/`rewind`/`lsp`/`github`。
- **REPL 启动 flag 生效**：`--thinking` / `--metrics` / `--image`。
- **TUI 启动 flag 生效**：`--thinking` / `--trace` / `--metrics` /
  `--no-auto-compact` / `--image`；`/trace` 现在能显示真实路径。
- `RuntimeOptions` 统一承载 `api_key` / `trace` / `metrics` / `auto_compact` /
  `tools` / `mcp_retry_interval_s`，所有前端只负责填值。

### Fixed

- REPL `/compact` 之后新消息继续写入旧会话文件；现在会切到 `*-compact.jsonl`。
- REPL `/model` 用裸 catalog：`config.toml` 里的自定义模型切不过去，跨 provider
  切换仍带旧 api_key、thinking 与 session id 不更新；现在走共享的
  `apply_model_switch`（与 TUI 的 `ModelManager` 同一实现）。
- REPL 的 `/reload` 现在通过 `Runtime.reconcile_async()` 重连 MCP 并重建工具/提示词；
  `/mcp retry` 保留原来的逐服务状态输出。
- REPL 驱动运行改走 `ChatController`：自动压缩、滞留插话续跑、`/retry` 的
  语义与 TUI 一致（插话在下一轮结束前送达，不再滞留到下一次用户输入）。

## v0.6.3 — 2026-11-02

**TUI fix: the sidebar reorders live rows without taking the app down.**

### Fixed

- **Sidebar row reorder crashed the TUI** (`zenagent/cli/tui/widgets/sidebar.py`):
  `SidebarSection._sync_order` called `Widget.move_child(row, index)`
  positionally, but Textual 8 declares
  `move_child(child, *, before=..., after=...)`. The first in-place reorder of
  mounted rows — a second subagent starting while the first row was already on
  screen — raised
  `TypeError: Widget.move_child() takes 2 positional arguments but 3 were given`
  and killed the agent. The call now passes `before=index`, and a freshly
  mounted row is positioned in the same refresh (`mount()` registers a row in
  the parent's child list before its Mount event) instead of a tick later.
- **`UsageRow.plain` read the removed `Static.renderable`**
  (`zenagent/cli/tui/widgets/rows.py`): Textual 8 moved the accessor to
  `Static.content`. Latent in this release (nothing read the property yet), so
  it would have surfaced later as an `AttributeError`.
- **Empty-context placeholder used the English heading**
  (`zenagent/cli/tui/widgets/sidebar.py`): it looked up `"Context"` instead of
  the section key, raising `AssertionError` under a zh locale when the context
  report was empty. It now matches the key, like every other section.

Tests: `test_new_subagent_inserts_above_already_mounted_rows` reproduces the
crash (TypeError before the fix);
`test_usage_row_plain_returns_the_rendered_tail` and
`test_empty_context_placeholder_resolves_under_chinese` pin the other two.

## v0.6.2 — 2026-11-01

**LSP fix: rename now returns the full cross-file workspace edit.**

### Fixed

- **`lsp` rename lost edits** (`zenagent/tools/lsp.py`), two defects found by
  exercising the tool against a real pyright during the demo:
  - **Cold-start race**: pyright answers `textDocument/rename` while a freshly
    opened document is still being analyzed, and the answer then contains only
    the open file's edits — cross-file renames were silently incomplete. Rename
    now waits (best effort, ≤8 s) for the document's first
    `publishDiagnostics`, the analysis-complete signal, before asking.
  - **Unrendered response shape**: pyright returns `documentChanges` with
    kind-less `TextDocumentEdit` entries; the formatter only knew
    `changes` and `kind: rename`, so every pyright rename rendered as
    "(empty workspace edit)". Both shapes now render, including per-edit lines.
- Tests: the fake LSP server simulates the race (diagnostics 300 ms after
  didOpen; partial rename before, full edit after) and a regression test pins
  the two-file edit; a formatter unit test covers the `TextDocumentEdit` shape.

## v0.6.1 — 2026-11-01

**Update check: revalidate the PyPI cache every hour instead of once a day.**

### Changed

- **Update check cache TTL: 24 h → 1 h** (`CACHE_TTL_S` in `zenagent/update_check.py`).
  A cached PyPI answer is revalidated every hour, so a release published after the
  last check is reported within the hour instead of the next day. The
  once-per-version `notified` dedupe, the background-only lookup and the silent
  failure handling are unchanged; `README.md` now documents "at most once an hour".

## v0.6.0 — 2026-11-01

**P1/P2 completion: tool registry and world tools (LSP, GitHub, checkpoint/rewind),
a reconciling reload path, and the remaining TUI/REPL surfaces from the omp gap study.**

Plan: `docs/superpowers/plans/2026-11-01-p1-p2-completion.md` (M1–M6). Executed on
`feat/p1-p2-completion` and merged fast-forward; `bash scripts/check.sh` is the gate.

### Added — tools

- **`checkpoint` / `rewind`**: the model marks an exploration, then replaces it
  with a report. Implemented as a request projection (`Runtime._transform_context`)
  so the transcript on disk stays append-only; session changes clear stale
  markers.
- **`lsp`**: stdio JSON-RPC client (Content-Length framing, server→client request
  answers, diagnostics wait) exposing diagnostics/symbols/references/definition
  plus a rename that returns the workspace edit without writing. Servers
  (pyright, typescript-language-server) are discovered on PATH; a missing server
  is a per-action error, not a disappearing tool.
- **`github`** (conditional): `pr_view` / `pr_diff` / `pr_checks` / `run_logs`
  through the `gh` CLI, read tier, registered only when `gh` exists.
- **`read_file` `line_numbers`**, **`glob` gitignore filtering** (root
  `.gitignore`, `!negation`, `include_ignored` opt-out) and **`sort=mtime`**;
  `write_file`/`edit_file` preserve the executable bit (regression-tested).
- **MCP call-level reconnect**: a transport failure drops the client, reconnects
  once and replays the call once; JSON-RPC errors and timeouts are never retried.
- **Tool registry with `hidden` / `default_inactive`** (`agent/registry.py`):
  the kernel declares visibility, the assembly layer decides it; hot reload
  (`/reload`, MCP late connections, extension changes) goes through
  `Runtime.reconcile()` / `reconcile_async()` and rebuilds the prompt once.
- **Tool context for hooks**: 4-arg `before_tool_call` and 3-arg
  `after_tool_call` receive a `ToolContext` (call id, resolved tool, cwd,
  approval tier, timeout); a before hook may rewrite arguments, which are
  re-validated against the schema without touching the transcript.
- **Responses adapter** now fits `max_output_tokens` to the context window like
  the other three adapters (it could 400 on a long prompt).

### Added — TUI

- **`/plan-review`**: read-only plan overlay; `a` approves and switches to
  `full`, `k`/`esc` keeps planning.
- **`/hotkeys`**, **`/usage`**, **`/mcp add`**, **`/todo`** overlays: binding
  sheet, usage dashboard (current session + recent-session aggregate), MCP add
  wizard (atomic `mcp.json` write, 0600, then reconnect), and an editable todo
  list sharing the model tool's sidecar.
- **Consecutive `read_file` cards fold** into one expandable `read_group`.
- **Per-family tool-card heads** for task/todo/ask/wait/web_search/fetch/list_dir;
  `NoticeRow` gained a warning level.
- **Status band**: real git branch + staged/modified/untracked counts (cached
  3s, degrades to hidden outside a repository), `cache_read` / `cache_write`
  segments; `n queued` now survives width degradation.
- **Keys**: `f5`/`alt+r` retry, `shift+ctrl+p` reverse model cycle,
  `alt+shift+p` plan toggle, `ctrl+g` external editor, `ctrl+v` clipboard
  (image path attaches, text inserts), `ctrl+shift+o` show/hide tool cards,
  `alt+l` display reset.
- **Esc layering** in palettes (clear search, then close) and menu re-request
  focuses the open panel instead of stacking.
- **Image lines** in user turns render as their own dim row.

### Added — CLI / app

- **REPL**: running-tool progress line; `/pin` `/new` `/settings` `/search`
  `/doctor` `/todo` `/jobs` `/copy` `/btw` `/shake` `/handoff` `/add-dir`
  `/remove-dir` `/dirs` `/fresh` `/trace`.
- **TUI**: prompt-template and extension-command submissions; `/import`;
  `ctrl+g` editor and `ctrl+v` clipboard.
- **`/jobs`** lists/kills background jobs (`JobManager.kill`); **`/shake`**
  drops tool results/images/thinking into a new session file; **`/btw`** asks a
  throwaway side question; **`/copy`** uses the system clipboard; **`/handoff`**
  writes a handoff markdown then compacts; **`/add-dir`** `/remove-dir` `/dirs`
  track extra roots; **`/fresh`** resets display state.
- RPC events carry a bounded `partial_result` tail; headless documents that it
  ignores progress updates on purpose.

### Fixed

- `RunStatus.git_branch` was dead code: the status band advertised a git
  segment that never rendered.
- The 3-arg `after_tool_call` hook no longer crashes on an unknown tool (the
  context carries `tool=None`).
- Doc drift: tool counts, REPL command lists, provider adapter count and the
  `git` segment description are corrected in README/guides/feature-map.

## v0.5.1 — 2026-11-01

**Hand-slip guardrails with `/restore`, a visible mid-run input queue with steering, and one-Enter `/model` switching.**

### Added

- **Workspace fence**: `write_file`/`edit_file` paths are classified after `~` expansion and
  symlink resolution; writes outside the project root need confirmation interactively and are
  refused headless unless `--allow-outside PATH` (repeatable, also `[safety] allow_outside`).
  The system temp directory stays allowed by default.
- **Protected paths**: writes to `~/.zenagent/**`, `~/.ssh`, `~/.aws`, gcloud/kube/docker
  credential stores and private-key filename patterns need confirmation; refused headless
  unless `--allow-protected`.
- **Destructive-command tier**: `git reset --hard`, `git clean -fdx`, `git checkout -- .`,
  `git stash drop|clear`, `git push --force`, `sudo …`, `curl … | sh`, recursive `rm` outside the
  workspace, `find -delete`, `truncate -s 0`, `shred`, `dd of=<file>` now need confirmation.
  This also fixes the long-documented but unimplemented `curl … | sh` detection.
- **Write snapshots + `/restore`**: every successful `write_file`/`edit_file` records the previous
  bytes under `~/.zenagent/projects/<key>/backups/`; `/restore`, `/restore list` and
  `/restore <n>` put a run's files back and skip files the user changed afterwards. Works in
  the TUI and the REPL; headless runs are journaled too (no restore surface).
- **TUI approval dialog**: risk badges (`outside workspace` / `protected path` /
  `destructive command`) and a bounded diff preview for write/edit calls.
- **`~` expansion** in filesystem tool paths (previously the tool wrote a literal `~/…`
  directory while the permission gate expanded it).
- `[safety]` and `[backup]` config sections (global layer only; the project layer rejects them).

### Changed

- `full` mode and `--yes` no longer auto-approve confirm-level risks: outside/protected writes
  and destructive commands get a confirmation (interactive) or a refusal naming the flag
  (non-interactive).
- Headless runs now write snapshots unless `[backup] enabled = false`.
- `/undo` still only rewinds the transcript; `/restore` is the file-level counterpart.

### Fixed

- **A provider 400 no longer poisons the whole session.** An aborted turn that produced only
  thinking (or a failed turn with empty content) was stored as an assistant message with
  `content: null` and no tool calls. Strict chat-completions endpoints reject that — DeepSeek
  answers `400 Invalid assistant message: content or tool_calls must be set` — and because the
  failed turn stayed in the transcript, every later turn replayed it and failed the same way:
  the session was permanently broken (GLM tolerated it, which made the failure look
  provider-specific). Requests now go through a replay-safe transcript view
  (`zenagent/providers/history.py`) that drops failed/aborted turns with no text, partial
  thinking, and tool calls whose results are missing; a text-less assistant turn serializes as
  `content: ""` instead of `null`.
- **Provider errors are debuggable.** `post_stream` now reads the error body and appends the
  provider's own message to the raised `HTTPStatusError` (e.g. the DeepSeek reason above),
  instead of surfacing a bare `400 Bad Request` line.

### Tests

Offline suite covers the risk matrix, journal/restore semantics, config layering, approval UI and
command wiring; `bash scripts/check.sh` is the gate. Replay-safety projection, the request view
and provider-error text are covered by `tests/test_history_replay.py` plus additions to the
adapter and transport suites.

### TUI pending queue and steering

**Mid-run input now has a visible home above the composer and can be promoted into the running turn without waiting for the run to end.**

- **Pending band**: messages typed while a run is in flight render in a dock band between
  the status line and the prompt — `Queued · n` for follow-ups that send after this run,
  `Steering · n` for input injected at the next step boundary. Rows are clipped, newlines
  fold to `↵`, more than six message rows collapse into `… n more`, and the band hides
  itself when both lanes are empty. The status-band counters and the sidebar runtime row stay.
- **Steering without interrupting**: `ctrl+s` with a draft steers the running turn; with an
  empty composer it promotes the newest queued message instead. Clicking a queued row in the
  band promotes it too; steering rows are read-only (the steering channel is text-only, so a
  queued message with images reports that it still waits for the run to end).
- **`ctrl+x` clears both lanes** (queue and steering) instead of only follow-ups.
- **No stranded steering**: a steer typed after the last step boundary now continues the run
  so the model answers it at the next request; when the run ended in error or was
  interrupted, the undelivered text becomes a visible queue entry instead of hanging
  invisibly, and it no longer gets spliced behind the next prompt.
- **Pending doesn't cross conversations**: session switch, `/new`, `/undo`, `/fork` and
  `/retry` drop pending messages with a one-line notice; compaction keeps them (same session).

### TUI `/model` switches in one Enter

**`/model` now behaves like `/mode`: a value reaches the runtime directly instead of making the user pick twice.**

- **The argument is applied**: `/model <id>` — including Enter on a value hint after `/model `
  — switches immediately. The command used to drop its argument and open the model picker, so
  completing a model in the hint list then pressing Enter asked for the same choice a second
  time. Only a bare `/model` (or `alt+p`) opens the picker.
- **One implementation for both entry points**: the picker callback and the argument path now
  share `_apply_model`, so banner healing (a switch to a keyed model dismisses the missing-key
  banner), the success toast and the status repaint cannot drift.
- **Value hints lead with the current model**, then usable models, then keyless ones — a blind
  Enter on `/model ` is a no-op rather than a switch to a model whose key is missing.

## v0.5.0 — 2026-10-31

**Two appearances and a bilingual interface: dark/light themes on one colour-token source, and en/zh UI text with live switching.**

### Added

- **Dark/light appearance (`theme = auto|dark|light`)**: one colour-token
  source (`zenagent/app/appearance.py`) now feeds the TUI (two registered
  Textual themes plus CSS variables, with the Rich palette bound at runtime),
  the REPL renderer, and `--theme`. `/theme` and `/settings → Theme…` switch
  live: CSS repaints and the transcript/status band rebuild from the same
  tokens, without interrupting a running turn. `auto` follows the terminal
  through `COLORFGBG` and falls back to dark. Legacy REPL themes
  (`default|mono|solarized|<path.json>`) keep working, REPL-only.
- **Interface language (`language = auto|en|zh`)**: a stdlib-only message
  catalog (`zenagent/i18n/`) now drives every user-facing string in the TUI,
  the REPL, slash-command descriptions and argument hints, approval/ask dialogs
  and command output. `/lang`, `/settings → Language…` and `--lang` switch it;
  `auto` follows `LANG`/`LC_ALL` (zh prefix → Chinese) and the choice persists
  in `settings.json`. Switching is live (command registry rebuild, sidebar
  headings and Rich text repaint) and never interrupts a running turn. Types
  labels (`command ·`/`template ·`/`extension ·`/`skill ·`) and CJK-aware
  clipping ship with it; model-facing prompts, tool schemas and skill bodies
  stay English by design.

## v0.4.5 — 2026-10-31

**TUI work-panel polish: resize, context composition, inline checklist, job logs.**

### Added

- **Drag-resizable sidebar**: a one-column grab handle between the transcript
  and the panel; width clamps to 20–60 columns, the main column keeps at least
  30, and rows/strip bars re-clip to the real content width.
- **Context section + breakdown overlay**: the sidebar shows window usage, a
  per-slice stacked bar (the remainder is free space) and the two biggest
  contributors; clicking opens a read-only table with exact block character
  counts and estimated token shares (system prompt, AGENTS.md, skills,
  extensions, plan note, tool schemas, session, free space).
- **Inline todo list**: the sidebar lists every task (phase header + one
  clipped line each) instead of a single summary; clicking a row opens the
  existing full-text overlay.
- **Job logs**: background-job rows are clickable and open a read-only overlay
  with the command, status, duration and captured output (truncation is called
  out); a running job's log refreshes with the 1 s poll.
- **Semantic palette** (`zenagent/cli/tui/palette.py`): widgets take colours
  from one module; sidebar sections get one quiet accent each and state glyphs
  (running/done/failed/blocked) are coloured by meaning.

### Fixed

- Status-band segments degraded for the terminal width instead of the dock
  column and were not re-rendered when the sidebar was resized; they now use
  the actual column width and repaint on toggle and drag.
- Context composition: a resumed session (no provider usage yet) fell back to
  cumulative usage and could read `ctx 312%`; the total is now the estimate.
  Slice percentages use the model window as the denominator (with a
  `free space` row) instead of the used total.

### Tests

1487 offline tests; `bash scripts/check.sh` clean and packaging verified with
`scripts/release-check.sh`.

## v0.4.4 — 2026-10-31

### Added

- **User-side skill invocation (`/skill:<name>`)**: skills now appear in the
  REPL and TUI slash completion with their descriptions, line-start and
  mid-sentence (`please /skill:review this`). Submitting reads SKILL.md and
  injects the full body as a user message (omp-style), so the model does not
  have to decide to call `read_skill`; TUI renders it as an expandable
  `✦ skill:<name> · args` chip. Unknown names are reported with the available
  list; `--no-skills` keeps them out of the menu.
- Slash completion entries carry type labels (`command ·`, `template ·`,
  `extension ·`, `skill ·`) so same-name entries are distinguishable.
- **TUI work panel**: a sidebar with todo, subagent and background-job
  sections, a background-work strip above the prompt, a read-only todo overlay
  (HUD click and palette entry), and a once-per-second job poll while work is
  live. `RunStatus` now carries job/subagent view models for the panel and
  desk chrome.
- **Subagent transcripts**: `task` children persist session-scoped transcripts
  (bound, carried and trashed with the session), stream progress live, and can
  be read in a read-only transcript view swapped into the TUI main area, with
  resume integration and a completion banner.

### Changed

- The TUI transcript is now built through an extracted `TranscriptBuilder`
  shared by the live event path and session resume/reload.

## v0.4.3 — 2026-10-31

### Changed

- **Prompt subsystem, behavior-neutral.** Every fixed prompt string now lives in
  `zenagent/prompts/blocks/` (26 blocks plus the `task` subagent's read-only
  child prompt), assembled by a single contract (`compose_system` /
  `compose_compact` / `tool_description`) shared by the TUI, headless, REPL,
  RPC and eval paths. Adds the `zen prompts list|show|estimate` command, a
  byte-parity golden suite against v0.4.1, source/budget gates, and a wheel
  packaging check. No prompt text changed; content experiments land later.


## v0.4.2 — 2026-10-31

### Fixed

- **Collapsed thinking rows could wrap to two lines on Python 3.14.** The
  one-line preview is now enforced by CSS (`height: 1; text-wrap: nowrap`) and
  expansion opts back into `height: auto; text-wrap: wrap` via an `expanded`
  class; the widget also re-renders after the first layout pass, so a stale
  pre-layout width can no longer produce an extra row. This was the py3.14 CI
  failure on both ubuntu and macos.

## v0.4.1 — 2026-10-31

**Autonomy slice: delegate, ask, keep the big artifacts.** Pulls three v0.5-plan
items forward (see `docs/research/omp-cli-study/12-v0.5-plan.md`).

### Added

- **`task` (read-only subagent)**: delegates a self-contained research job to a
  child `Agent` (same model/stream, read-only tools, own context guard, no
  session, depth 1); the parent gets a `<task-result status cost tokens>` envelope
  instead of the child transcript. The child follows live model/key/thinking
  (so `/model` affects subagents), shares the session artifact sink, and its
  spend counts toward the parent's `--max-cost` guard.
- **`ask` (structured questions)**: read-tier tool asking the user 1–5 questions
  with 2–6 options. The TUI shows framed dialogs (number keys/clicks, multi-select,
  Esc cancels), the REPL prompts in the terminal (input is serialized with
  steering), and headless/RPC runs degrade to a non-error "continue conservatively"
  note. Answers are validated against the offered options.
- **Artifact spill**: results over the kernel budget are written to
  `<session>/artifacts/<session stem>/` (atomic, 64 files / 8 MiB per session,
  0600), the truncation notice points at the path, `details.artifact` lets the UI
  surface it, and `read_file` can read it back. Spilling failures degrade to the
  old plain truncation.
- **Subagent accounting**: `RunStatus.subagent_cost/tokens` and
  `RunMetrics.subagent_cost/tokens` (per-run metrics keep subagent spend apart
  from the parent's own usage).

### Changed

- `task`/`ask` are read-tier: plan mode allows read-only delegation and user
  questions; the plan-mode prompt lists both.
- The `Runtime.session` setter now retargets both the artifact sink and the todo
  sidecar, covering retry/compaction paths that assign sessions directly.

### Fixed

- Subagents kept the bootstrap model after a `/model` switch.
- `--max-cost` did not bound subagent spend.
- The REPL ask handler could race the steering reader for stdin lines.
- Child output could spoof the enclosing `</task-result>` tag; answer labels are
  now validated; `ask` is abort-aware.

## v0.4.0 — 2026-10-31

**Tool kernel hardening, orchestration and background jobs.** This release is
the first pass of the omp tool-gap study
([`docs/research/omp-cli-study/10-tools-gap.md`](docs/research/omp-cli-study/10-tools-gap.md)):
make the existing tools trustworthy and recoverable before adding breadth.

### Added

- **Tool governance**: `AgentTool.approval` (`read`/`write`/`exec`) consumed by
  the permission gate; MCP `annotations.readOnlyHint` maps to the read tier;
  `before_tool_call` now receives the resolved tool as its third argument.
- **Target-scoped approvals**: "always" grants remember a file path or a
  `bash` command (directories cover one level); the TUI approval dialog and
  REPL prompt show exactly what the grant covers.
- **Result budget**: one kernel-level budget for every tool result (built-in,
  MCP, extension): text over 40 KB keeps head+tail, overlong lines are
  middle-truncated, images pass through.
- **File tools**: `read_file` pages with `offset`/`limit` (default 400 lines,
  cap 2000, next-page hint); `write_file` refuses writing back a truncated read
  projection; `edit_file` gains `replace_all` and both tools preserve an
  existing file's CRLF/BOM convention.
- **Deadlines and errors**: per-tool `timeout_s` + `TOOL_TIMEOUTS` table with a
  kernel `asyncio.wait_for`; `ToolResultAgent.error_kind` on every degraded
  result; cross-turn loop guard for repeated identical tool rounds (poll-like
  commands and `wait` are exempt; the corrective is model-only and never
  persisted).
- **Request fitting**: output-token caps are fitted to the context window
  (messages + tool schemas + CJK/image estimates) in all three provider
  adapters.
- **`todo` tool**: session-scoped checklist (`<session>.todo.json`, content
  addressed, nine ops, atomic batches) with a one-line TUI HUD and a compact
  tool-policy prompt.
- **Search and web**: file-paged `grep` (`skip`, 20 files/page, 20 hits/file);
  `fetch` readability extraction (`<article>`/`<main>`, page chrome removed,
  `details.method`); `glob` gains `limit` and `include_hidden`.
- **Background jobs**: `bash async: true` starts a job (`bg_N`), `wait` collects
  its result (read tier, abort-aware, unknown-id errors); `Runtime.close()`
  releases the manager when the last runtime goes away.
- **Shell abstraction**: foreground bash and background jobs share one
  `resolve_shell()`; `ZENAGENT_SHELL=posix|powershell|pwsh|cmd|<path>`.
- **Observability**: `agent_end.tool_stats` (per-tool calls/errors/ms) is
  written into `MetricsRecorder` run metrics as `tools`.
- **Docs**: the omp tool-gap study (`10a`–`10e`), `README`/guide/internals
  updates, and the v0.5 plan (`12-v0.5-plan.md`).

### Changed

- `read_file` now returns 400 lines per call by default (whole-file reads are
  still byte-exact); page numbering and next offsets are reported.
- `glob` hides dotfiles by default (`.git` always); `grep` pages by file instead
  of returning one flat 200-match list.
- `web_search`/`fetch` are read-only: allowed in plan mode and by `--read-only`
  (previously the permission gate denied them outside full mode).
- Bash "always" grants are exact commands (a two-word prefix could leak consent
  across `&&`, multi-line scripts or wrapper commands).
- File writes are serialized against parallel tool batches (`write` tier is
  exclusive); sequential tools now wait for the parallel batch instead of
  running on a second track.
- Windows: `bash`/background jobs default to `pwsh` → `powershell` → `cmd`
  (previously `create_subprocess_shell` used `cmd.exe`); set
  `ZENAGENT_SHELL=cmd` for the old behavior.

### Fixed

- Plan/non-interactive ask mode refusing network research tools.
- A tool raising `TimeoutError` without a kernel deadline aborting the run.
- Truncated reads being written back over the file (silent data loss) —
  including the boundary case where the page plus its footer is longer than the
  file.
- Approval prompts claiming a tool-wide session grant while caching a narrower
  target (and blank targets degrading to tool-wide grants).
- Compaction/REPL `/retry` losing the todo sidecar binding.
- `web_search` being killed by the kernel deadline while the provider chain was
  still falling through to keyless providers.

### Tests

`bash scripts/check.sh` (ruff + offline pytest) is the single gate; the release
check adds wheel/sdist install verification (`bash scripts/release-check.sh`).
This release's suite: 1223 tests.

## v0.3.0 — 2026-10-30

Textual TUI release: single-column dock layout, status band, tool cards with
streamed progress, session picker/rename/delete/fork, approvals, plan/ask/full
modes, image attachments, update notice, and the first omp TUI study docs.
