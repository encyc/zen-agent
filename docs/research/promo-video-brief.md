# ZenAgent 宣传片 · 成片文档（OpenMotion 直接可用）

- **状态**：v2 定稿（已合并 product / arch / compare / story / visual 五工位调研 + 独立核验逐条复核）
- **基线**：`main` @ `b21d9fb7` · **ZenAgent 0.22.1**（2026-12-21）· 对外事实快照日期 **2026-12-21**
- **用途**：交给 OpenMotion skill（`openmotion-director` 工作流 + `hyperframes`）做 16:9 宣传片；本文件同时是**分镜脚本 + 证据表 + 事实边界清单**
- **参考样本**：`/Users/mac/JustGit/promo/`（`REVIEW-zh.md`、`openmotion-src-zh/SPEC.md`、`STORYLINES.md`）——结构、字号、颜色、hyperframes 写法都从那里继承

---

## 0. 成片规格（下游只认这一张表）

| 项 | 值 |
|---|---|
| 画幅 / 码率目标 | 16:9 · **1920×1080** · 30 fps · H.264 High + AAC stereo 48 kHz |
| 时长 | **90.000 s（2700 帧）**，**150 拍**整（100 BPM，每拍 0.6 s，所有切点落 0.6 s 网格） |
| 场数 | **16 场**（含 3 个对比证据场） |
| 旁白 | **无**（中文屏幕文案/字幕版） |
| 配乐 | 原创程序化合成 90.0 s 整轨（100 BPM，参考音量 `0.86`，对标 JustGit 实测 −15.0 LUFS / true peak −1.6 dBFS），**无第三方采样** |
| 字体 | 中文 **Noto Sans SC** 可变字重 TTF（随工程打包 + OFL 许可证）；西文品牌 **Inter 900**；代码词 **JetBrains Mono 700** |
| 色彩 | 底 `#0b0c10` · 墨白 `#e6e8ee` · 目标 indigo `#5e6ad2` · 语义色 蓝 `#60a5fa` / 绿 `#34d399` / 紫 `#a78bfa` / 琥珀 `#fbbf24` / 粉（全片仅一张反白桥段卡；无渐变光效、粒子、无限循环动画） |
| 产品名 / 命令 | **ZenAgent** / `zen` / PyPI `zenagent-py` |
| 画面真实性 | 只用**真实截图（fixture，须标注）+ 真实终端输出**；不伪造 UI 控件、不伪造模型回复 |

---

## 1. 主线（through-line）

**推荐（与 README 定位句同源：*read, embed and change*）：**

> **读得完。嵌得进。改得动。**

三动词 = 三幕，每一幕都能落到证据：

| 幕 | 词 | 证据链 |
|---|---|---|
| 一 | 读得完 | 唯一运行时依赖 `httpx`（`pyproject.toml:25-27`）；七层依赖只向下（`docs/architecture.md:30`，`tests/test_layering.py` 钉死）；`zenagent/` 384 文件 / 103,107 行；import 环 0 |
| 二 | 嵌得进 | `Agent(...)` + `subscribe` 30 行（`docs/guide/rpc-sdk.md`）；`zen rpc` JSONL `PROTOCOL_VERSION = 5`；五入口共用 `bootstrap.prepare()`；桌面端 = Tauri 壳 + 1,459 行 Rust 走同一个 `zen rpc` |
| 三 | 改得动 | `SKILL.md`/模板/`ext.py`/`mcp.json`/plugin manifest 全是文件，`/reload` 当场生效；4 个协议适配器；许可 MITNC-1.0 允许改、允许商用 |

**对比句（承袭 JustGit 的「先承认，再讲差异」）：**

> **「大 agent 能做的，我们也能做。」**
> **「大 agent 没做的，是把内核留在你能读完、嵌进自己进程、亲手改的体量。」**

> ⚠️ 全片口径纪律：不用「唯一」「最强」「最好」；不用任何 benchmark 分数（`docs/za/zhihu-zenagent-v2.md:99` 自己写着「不放没有出处的评测分数」）；所有数字带日期与口径。

---

## 2. 卖点表（上屏候选，每条带证据）

| # | 卖点一句话（≤14 字） | 证据（路径:行 / 实测） | 画面 | 诚实边界 |
|---|---|---|---|---|
| P1 | **一个运行时依赖：`httpx`** | `pyproject.toml:25-27` dependencies 仅 `httpx>=0.28.1`；AST 实测内核面第三方 import 只有 httpx；`uv pip compile zenagent-py` = 8 包（含自身）、`[cli]` = 18 包 | 巨字「1」+ chip `httpx`；`uv pip` 说明 | 「只有 1 个**直接**运行时依赖」；说装机包数时必须写「Python 生态 · `uv pip` 口径」 |
| P2 | **五个入口，一个内核** | `README.md:90`（TUI / REPL / headless / `zen rpc` / `zen acp`）；`zenagent/app/runtime/bootstrap.py:89 prepare()` 被 7 处调用 | 五 chips 横排 + 第六卡「桌面端 = 另一个客户端」 | headless（`-p`）走 `views=False`，能力最少，别说「五个完全一样」 |
| P3 | **七层，依赖只向下** | `docs/architecture.md:30`：`cli → bot → app → tools → agent → providers → types/events`；`scripts/import_graph.py` → `files: 384 edges: 1569 cycle groups: 0`；`tests/test_layering.py` | 七层条自下而上点亮 + 向下箭头 | 「0 环」是当前快照口径 |
| P4 | **桌面只是又一个客户端** | 桌面壳 `desktop/src-tauri/crates/zenagent-desktop-core/src/{lib.rs:186,rpc.rs:1273}` = **1,459 行**；`PROTOCOL_VERSION = 5` 双侧钉死（`zenagent/cli/rpc/codec.py:26` ↔ `desktop/src/rpc/types.ts:49`，`tests/test_rpc_contract.py`） | 桌面截图 + 一条 `zen rpc` 连线；或 1,459 行数字 | 只能讲**我们自己的结构**；闭源对手是否共用内核不可核查；OpenCode 亦有 client/server 与 Web UI，不能说「只有我们做分离」 |
| P5 | **三十行，嵌进你的程序** | `docs/guide/rpc-sdk.md` 的 Python SDK 示例；`examples/embed.py`；`zenagent/py.typed`（PEP 561） | 三行真实代码逐行入 + `subscribe` 回调 | 对手的 Agent SDK 也能嵌，差别是**嵌入方式**（进程内对象 vs 起 CLI 子进程） |
| P6 | **装它，8 个包** | 实测 2026-12-21 `uv pip compile --python-version 3.12`：`zenagent-py` **8**（含自身；7 个依赖 + `zenagent-py`）、`zenagent-py[cli]` 18、`aider-chat` **108**、`openhands-ai` **322**、`openai-agents` 38 | 数字对比两列 + 角标「Python 生态 · uv pip · 2026-12-21」 | 不与 npm 包比（Claude Code / Codex / OpenCode 的 npm 包 `dependencies` 为空，带平台二进制） |
| P7 | **判分是退出码，不是模型自我评价** | 交互：`/goal --check "<cmd>" <objective>`（`zenagent/app/goal/state.py:643-648`）；无头：`zen --goal --goal-check "<cmd>" -p "…"`（`zenagent/cli/main.py:401-410`）；判定 `returncode==0 → met`（`app/goal/verifier.py`）；`docs/reviews/2026-11-16-coding-harness-goal-designs.md` 结论「maker 不能同时是 checker」 | `/goal --check "pytest -q"` + 退出码 0 的盖章动效 | **`--budget` 已删除**（`state.py:649-652` 显式报错），`docs/guide/commands.md:96/113` 仍教它是残留；没写 check 命令就退回模型裁判 |
| P8 | **不装，来跑** | `.venv/bin/zen --version` → `zenagent 0.22.1`；`pyproject.toml:24` `requires-python = ">=3.11"`（发 3.11–3.14）；wheel 1,229,125 B / 520 条目 | 版本行 + 许可行 | 版本号发布前复核；`.python-version` 是 3.15 开发工具链，不是用户门槛 |
| P9 | **文件即扩展，`/reload` 当场生效** | `zenagent/skills.py:57 SKILL_FILE`；`zenagent/templates.py`；`zenagent/extensions.py:66-88 register_tool/register_command/…`；`app/runtime/skills_recompose.py:197 recompose()`；`/reload`（`app/commands/registry.py:401`）；`.agents/skills` 与 Codex/Cursor/Copilot/Gemini CLI 互通（`docs/guide/skills-templates.md:13-20`（:20 原话「`.agents/skills` 是跨 harness 的事实约定」）） | `SKILL.md` 落盘 → `/reload` → 列表 +1 | 内置 skill/模板数为 0（都是用户文件或插件自带），别说「自带 N 个技能」 |
| P10 | **权限是唯一的模式** | `plan` 只读 / `ask` 先确认 / `auto` 不打断（`README.md:29-30`）；`zenagent/app/modes.py:53 resolve_mode`；OS 沙箱 `tools/sandbox.py:425 SeatbeltBackend`、`:494 BubblewrapBackend` | 三档 chip 并列 + 沙箱角标 | README 原话「**The sandbox is a fence, not a verdict.**」；无后端主机上 `auto` 降级为 off；不防 prompt injection |
| P11 | **调度是一个文件** | `docs/guide/automations.md:20-28`（:23-28 代码块） 六种写法（`every 5m` / `daily 09:00` / `weekly mon-fri@09:00` / `monthly 1@10:00` / `once "…"` / `cron "0 9 * * 1-5"`） | 真实截图 `desktop-automations.png` + 时间轴注释框 | 调度器在**桌面应用后端**——「应用关了，任务就停」（`docs/guide/automations.md:4`）；`zen daemon` 已退役（`cli/main.py:654`）；README 里三处 "per-project daemon" 是旧说法 |
| P12 | **历史也是工具** | `list_sessions` / `search_sessions` / `read_session` 三个工具；`zen rpc` tools 实测 24 个工具（需 PATH 有 `gh` 才有 `github`，否则 23） | 工具名分栏排比 + 真实工具列表 | 工具数随插件/MCP/桌面开关变化；别说「固定 24 个」 |
| P13 | **模型按难度分档**（最新） | `zenagent/providers/router.py:46 VALID_TIERS = fast/balanced/strong`；`[router] enabled/fast/balanced/strong`（`zenagent/config.py:662-670`，**默认关闭**）；`/router on|off` | 三档刻度条（主对话不动，子任务从刻度出发） | 非 strict 模式会静默回退主模型；0.22.1（12-21）才合入，别当「成熟核心」讲 |

**不上屏的卖点**（易过时 / 负面 / 需上下文）：行数 103,107 / 20,903 这类代码量（除非注明口径与时点）、测试条数（4,309 Python / 853 桌面，天天变）、i18n key 数（781）、provider 数 17 / 模型 229（随厂商变）、RPC kinds 数（65，会增）、mypy 豁免 59 模块。

---

## 3. 对比章（公平、可核查）

### 3.1 对比矩阵（2026-12-21 快照）

| 维度 | ZenAgent 0.22.1 | Claude Code 2.1.353 | Codex CLI 0.179.0 | OpenCode 2.6.6 | Aider 0.86.2 |
|---|---|---|---|---|---|
| 许可 | **MITNC-1.0**（MIT + NO CLAUDE，排除 Anthropic 系；允许商用/转售；**非 OSI**） | 专有（`All rights reserved` + Commercial ToS） | Apache-2.0 | MIT | Apache-2.0 |
| 语言/运行时 | 纯 Python ≥3.11 | 闭源，原生二进制（npm `engines.node>=18` 仅装机） | Rust（`codex-rs` 177 workspace 成员） | TS + Bun（另 Rust CLI/桌面） | Python 3.10–<3.13 |
| 装机依赖 | 直接依赖 **1**；`uv pip compile` 8 包（含自身） | npm 包 deps 空 + 平台二进制 ×8 | npm 包 deps 空 + 平台二进制 | npm 包 deps 空；monorepo ~2.63M 行 | `uv pip compile` **108** 包 |
| 单内核多表面 | TUI / REPL / headless / `zen rpc` / `zen acp` + 桌面 | CLI + IDE + 桌面 + web（是否同内核不可核查） | CLI + IDE + 桌面 + Web | TUI + Web UI + 桌面 + `opencode run` + `opencode acp` | REPL + `--message` + streamlit；**无全屏 TUI** |
| 可嵌入 SDK | 进程内 `Agent(...)` + `subscribe`；`zen rpc` v5 | `claude-agent-sdk` 包装 `claude` CLI **子进程** | `@openai/codex-sdk` / `openai-codex`（拉 `openai-codex-cli-bin`）+ app-server | `@opencode-ai/sdk` + `opencode serve`（HTTP） | **无官方 SDK** |
| MCP | 是（stdio + Streamable HTTP，手写客户端） | 是 | 是 | 是 | 核心无（社区桥） |
| subagent / 编队 | `subagent` 子代理 + `/swarm`（worktree/branch 隔离、消息板） | subagents + agent teams + `--worktree` | subagents + worktrees | build/plan + `@general` | **无** |
| 定时 | `automations`（6 种写法，随桌面应用） | 会话内 `/loop` + cron；云端 scheduled tasks | ChatGPT 侧 scheduled tasks | 桌面 crate `features/automations` | **无** |
| 插件 / 扩展 | 5 件文件驱动 + `/reload` | plugins/markets/**mods**（≈35 个 hook 事件） | plugins/hooks/skills | plugins + agents/skills | 无 |
| 界面 i18n | en/zh 两套目录（prompt 故意不翻） | 文档多语 | 文档多语 | 18 个 locale | 无 |

**一手来源（2026-12-21 取回）**：`code.claude.com/docs/en/{overview,agent-sdk/overview,agent-sdk/hosting,hooks,scheduled-tasks,skills,sub-agents}.md` · `learn.chatgpt.com/docs/{customization/overview,hooks,automations,extend/mcp}.md` · `developers.openai.com/codex/sdk` · GitHub API `anthropics/claude-code` / `openai/codex`（`codex-rs/Cargo.toml`） / `anomalyco/opencode`（`packages/*`、`packages/desktop/Cargo.toml`） / `Aider-AI/aider`（clone 扫 `aider/` 80 文件 20,285 行） · npm registry（`@anthropic-ai/claude-code`、`@openai/codex`、`@opencode/cli`、`@anthropic-ai/claude-agent-sdk`、`@openai/codex-sdk`、`@opencode-ai/sdk`） · PyPI（`zenagent-py`、`aider-chat`、`claude-agent-sdk`、`openai-codex`、`openai-agents`、`openhands-ai`） · 本仓实测（`uv pip compile`、`uv pip install --dry-run`、`scripts/import_graph.py`、`wc -l`）。

### 3.2 片中可用的三条对比钩子

| 钩子 | 主文案 | 副标 | 证据 | 公平约束 |
|---|---|---|---|---|
| **H2（对比主画面）** | 「装它，8 个包。」 | 「同一个 `uv pip compile` 口径：aider-chat 108。」 | 2026-12-21 实测 `uv pip compile --python-version 3.12`；`pyproject.toml:25-27` | 角标必须写「Python 生态 · `uv pip compile` 口径 · 含 zenagent-py 自身 · 2026-12-21」；不与 npm 比 |
| **H1（嵌进自己程序）** | 「SDK 里跑的是子进程。」 | 「`Agent(...)` 是一行 import。」 | Claude 官方 hosting 文档原文「spawns and supervises a `claude` CLI subprocess」；`openai-codex` 依赖 `openai-codex-cli-bin`；本仓 `examples/embed.py` | 只说**嵌入方式**，不说「它们不能嵌入」；主动承认 Claude 的 hooks/权限面更深 |
| **H5（判分）** | 「判分，不是问自己。」 | 「`/goal --check "pytest -q"`：退出码说了算。」 | `zenagent/app/goal/state.py:643-648`、`cli/main.py:401-410`、`app/goal/verifier.py`；`docs/reviews/2026-11-16-coding-harness-goal-designs.md` | 不说「它们不验证」；Claude 也要求可失败条件进对话 |

### 3.3 两条**绝不能**用的对比

1. **「Claude Code 闭源所以你不能改它」** → 它有 ≈35 个 hooks 事件、plugins/markets、**mods**（JS/TS 可改界面绘制）、skills、subagent、`--worktree`、Agent SDK、`-p --output-format json`。能站住的只有「**它的 loop 不对外**」。
2. **「对手缺 X」型第三方事实**（Aider 无 MCP、OpenCode 无 subagent、中文不是差异※）→ 第三方仓库事实易变、社区 fork 一堆；`@opencode/locale` 已有 18 locale，Claude 文档有 zh-CN。※ 我们的 i18n 卖点是「界面两套目录、prompt 故意不翻」，不是「只有我们支持中文」。

### 3.4 片中要**主动承认**的边界（比自夸更能立信）

1. 成熟度：作者原话「成熟度这一侧我们全面落后」（`docs/za/zhihu-zenagent-v2.md:91`）。
2. 定时任务随桌面应用（应用关了就不跑；`zen daemon` 已退役）。
3. `--goal` 的判据得**你自己写一条能失败的命令**，没写就退回模型裁判。
4. 沙箱是围栏不是安全边界；无后端主机上 `auto` 是关的。
5. bot 渠道是 **feishu / dingtalk / web（需 `[bot]` extra，本地 HTTP/SSE）/ mock** 四个适配器——不是「只有三类」，也别「五个渠道」。
6. 桌面端四张截图是 **fixture**（`desktop/README.md:142`：BridgeState 场景 2× 截取），片中角标写「演示数据」。
7. RPC 演示帧的字段是 `{"type":"tools"}`（`kind = request.get("type")`）；`{"type":"request","kind":…}` 会被拒——若上屏演示别写错。

---

## 4. 分镜表（v2 · 16 场 · 90.0 s · 150 拍）

| # | 时间 | 场景文件 | 主文案（大字 / 命令） | 副标（≤24 字） | 画面构成 / 动效 / 强调色 | 证据锚点（类型） |
|---|---|---|---|---|---|---|
| 1 | 0.0–6.6 | `s1-ways.html` | 三行 mono：`zen` / `zen --no-tui` / `zen -p "explain this repo" --json` | 行注：TUI 转录·工具卡·侧栏 / REPL 同一套命令 / headless 给脚本的 JSON；punch「同一个内核。随你怎么用。」 | 三行逐行亮（0.85/1.9/2.95 s），token 分色 蓝/绿/紫；细线 scaleX；4.4 s punch | `docs/guide/quick-start.md:36-38` 命令原文（文档承诺） |
| 2 | 6.6–11.4 | `s2-goal.html` | 「读得完。嵌得进。改得动。」 | 「一个纯 Python 内核。不是黑盒。」 | indigo `#5e6ad2` 满版；三词逐拍入（0.5/1.1/1.7 s），118 px Noto 900 | `README.md:9-11` 定位句（文档承诺） |
| 3 | 11.4–18.0 | `s3-kernel.html` | 头A「一个运行时依赖。」→ 头B（3.0 s）「七层，依赖只向下。」 | A「没有 node 运行时。没有编译步骤。」/ B「每一层都能单独换掉。」 | A：巨字「1」+ chip `httpx`；B：七根层条自下而上点亮（cli/bot/app/tools/agent/providers/types+events）+ 向下箭头 scaleY | `pyproject.toml:25-27`；`docs/architecture.md:30`；`scripts/import_graph.py` → 0 cycles（真实文件） |
| 4 | 18.0–21.0 | `s4-bridge.html` | 「大 agent 能做的，/ 我们也能做。」 | 「大 agent 没做的，是把内核留在你能读完、嵌进自己进程、亲手改的体量。」 | **全片唯一反白卡**（底 `#e6e8ee`、字 `#0b0c10`），118/146 px 黑体两行 + indigo bar scaleX；3.0 s 呼吸 | 作者定位句 `README.md:84-86` + H1/H2/H5（对比事实） |
| 5 | 21.0–26.4 | `s4a-install.html` | 「装它，8 个包。」 | 「同一个 `uv pip compile` 口径：aider-chat 108。」 | 两列数字对照（8 / 108）+ 角标「Python 生态 · `uv pip compile` 口径 · 含 zenagent-py 自身 · 2026-12-21」；8 个包名逐拍点亮（httpx/anyio/certifi/httpcore/idna/h11/typing-extensions/zenagent-py），108 侧灰阶 | 实测 2026-12-21（对比事实）；`pyproject.toml:25-27` |
| 6 | 26.4–33.0 | `s5-embed.html` | 「三十行，嵌进你的程序。」 | 「你的工具。你的存储。你的事件循环。」+ 注脚「官方 SDK 的嵌入：起一个 CLI 子进程。`Agent(...)` 是一行 import。」 | 三行真实 SDK 代码逐行入（0.9/1.8/2.7 s）；注脚 4.2 s 起；绿 `#34d399` 代码行 + 蓝 punch | `docs/guide/rpc-sdk.md` 示例、`examples/embed.py`；H1（对比事实） |
| 7 | 33.0–39.0 | `s5a-surfaces.html` | 「五个入口。一个内核。」 | 「桌面端是 Tauri 壳，复用同一个 `zen rpc`。」 | 五 chips 横排 stagger：TUI / REPL / headless / `zen rpc` / `zen acp`（蓝/绿/紫/琥珀/粉）+ 第六卡「桌面端 → 另一个客户端」indigo 描边；角标「协议 v5」 | `README.md:90`、`docs/guide/acp.md`、`PROTOCOL_VERSION = 5`（真实文件 + 文档承诺） |
| 8 | 39.0–45.6 | `s6-desktop.html` | 「桌面端是工作台。」 | 「Chat 看对话。Trace 看执行。」 | 真实截图 `desktop-chat.png` 满幅推近（scale 1.9→2.8），三处注释框（工具行/过程分组/任务清单）先后亮；角标「界面为当前版本 · 演示数据」 | `assets/screenshots/desktop-chat.png`（真实 fixture 截图） |
| 9 | 45.6–52.2 | `s6a-review.html` | 「改动，当场读。」 | 「分组变更 · 内联 diff · 提交图。」 | 真实截图 `desktop-review.png` 推近 + 两处注释框（绿 diff / 蓝 提交图） | `assets/screenshots/desktop-review.png` |
| 10 | 52.2–58.8 | `s7-automations.html` | 「到点自动跑。」 | 「一个任务 = 一段指令 + 一个时间表。」 | 真实截图 `desktop-automations.png` + 24h 时间轨琥珀描边；角标「调度随桌面应用」 | `assets/screenshots/desktop-automations.png`；`docs/guide/automations.md:20-28`（:23-28 代码块） |
| 11 | 58.8–64.8 | `s8-tools.html` | 「工具自带。历史也是工具。」 | 「子代理、任务清单、跨会话检索。」 | 排比 mono 词卡 stagger（每词 0.6 s 拍点）：`read_file` `edit_file` `bash async` `grep` `web_search` `subagent` `todo` `search_sessions`；2.4 s 脚注亮 | `docs/guide/tools-permissions.md` 工具表；RPC tools 实测 24 个（真实） |
| 12 | 64.8–70.8 | `s8a-goal.html` | 「判分，不是问自己。」 | 「`/goal --check "pytest -q"`：退出码说了算。」 | mono 命令一行 + 三拍：命令 → 退出码 `0` → 盖章「met」；琥珀 `#fbbf24` 强调；注脚「没写 check 命令，就退回模型裁判」 | `app/goal/state.py:643-648`、`cli/main.py:401-410`、`app/goal/verifier.py`；H5（对比事实） |
| 13 | 70.8–75.6 | `s9-modes.html` | 「权限是唯一的模式。」 | 「`plan` 只读 · `ask` 先确认 · `auto` 不打断。」 | 三档 chip：plan 紫 / ask 琥珀 / auto 绿；沙箱角标「Seatbelt · bubblewrap：一道围栏，不是判词」 | `README.md:29-30`、`tools/sandbox.py:425/494`（文档承诺 + 真实文件） |
| 14 | 75.6–79.8 | `s10-truth.html` | 「不装。」 | 「`zenagent 0.22.1` · MITNC-1.0 · Python 3.11+。」 | 快切：mono 小字三行依次亮，无画面元素，硬切；底部角标「2026-12 · 源码公开，MIT + NO CLAUDE」 | `zen --version` 实测；`pyproject.toml:3,24`；`LICENSE:1-2` |
| 15 | 79.8–84.6 | `s11-toolbox.html` | 「读得完。嵌得进。改得动。」 | 「一个能读完、能嵌进自己程序、能改的编码代理。」 | 三词回收逐拍点亮（同 s2 语法），目标行 indigo | 同 s2 |
| 16 | 84.6–90.0 | `s12-end.html` | 两行宣言「读得完。嵌得进。改得动。」 | CTA `github.com/encyc/zen-agent ↗` · 页脚「PyPI `zenagent-py` · MITNC-1.0 · macOS · Windows · Linux」 | 官方 logo（`assets/logo.png`，或 `docs/public/logo.png` 透明版 512×512）+ ZenAgent 字标 Inter 900 + Noto 900 宣言；尾拍收束 | `assets/logo.png`、`LICENSE` |

**节拍/呼吸表**

- 90.0 s = 150 拍；**15 个场间边界** + s3 场内 3.0 s 头切换 = 16 个切点，全部落 0.6 s 网格。
- 快切（≤4.8 s）：s4 反白 3.0 s、s10 真相 4.2 s、s2 目标 4.8 s、s11 回收 4.8 s、s9 模式 4.8 s。
- 呼吸点（6.0–6.6 s）：6.6 s = s1 开场 · s3 内核 · s5 嵌入 · s6 桌面 · s6a 审查 · s7 自动化；6.0 s = s5a 五面 · s8 工具 · s8a 判分；另 5.4 s = s4a 包数对比 · s12 片尾。
- 对比三连的位置：s4（观点）→ s4a（包数）→ s5 注脚（嵌入方式）→ s8a（判分），都在「承认对手」之后才讲差异。
- punch 回收点：s1 4.4 s、s2 3.0 s 后、s3 6.0 s、s5 4.2 s、s11 2.4 s。

---

## 5. 素材

### 5.1 已有（真实资产，可直接进工程）

| 文件 | 规格 | 用在哪 | 备注 |
|---|---|---|---|
| `assets/screenshots/desktop-chat.png` | 2880×2280 | s6 | fixture 截图（`desktop/README.md:142`），角标「演示数据」 |
| `assets/screenshots/desktop-review.png` | 3600×2160（最接近 16:9） | s6a | 同上 |
| `assets/screenshots/desktop-automations.png` | 2880×2000 | s7 | 同上 |
| `assets/screenshots/desktop-dark.png` | 2880×2280 | 备用（暗色氛围） | 同上 |
| `assets/logo.png` / `docs/public/logo.png` | 1536×1536 无透明 / 512×512 带透明 | s16 | 叠加用透明版 |
| `desktop/src/assets/zen-wordmark.svg` | 矢量 | s16 | 直接当字标 |
| Noto Sans SC 可变 TTF | OFL 1.1 | 全片中文 | 参考 JustGit 工程同款打包（`/Users/mac/JustGit/promo/fonts/noto-sans-sc/`），`@font-face` 必须写进**每个** composition |

### 5.2 可现场实测的真实命令输出（离线、不碰 API key）

> 全部在 `/Users/mac/zen-agent/.venv/bin/zen` 实测；建议用 `HOME=/tmp/zenhome` 隔离跑，避免个人路径与 key 数入镜。

```text
$ zen --version
zenagent 0.22.1

$ zen doctor                     # 隔离 HOME：28 行输出，尾行 26/26 checks passed
ok    python        3.15.0b3
ok    zenagent      0.22.1
ok    catalog       17 providers: ...
ok    sandbox       mode=auto · effective=workspace-write · backend=seatbelt
26/26 checks passed

$ printf '{"type":"tools"}\n{"type":"shutdown"}\n' | zen rpc
{"type":"result","id":...,"ok":true,"tools":[{"name":"read_file","approval":"read"}, ...]}   # 24 个工具

$ zen bot init --id mock-bot --channel mock   # 先有 .zenagent/bots/mock-bot.yaml
$ zen bot test                   # 离线 mock；无 bot spec 会直接失败
[PASS] zen bot test (bot=mock-bot, trace=…)
  streaming: updates=6 final_status=done
```

- 24 个工具名（默认配置 + PATH 有 `gh`）：`read_file, read_image, write_file, edit_file, list_dir, bash, wait, ask, glob, grep, list_sessions, search_sessions, read_session, automations, automation_edit, web_search, fetch, checkpoint, rewind, github, lsp, todo, subagent, subagent_control`。
- `zen automations add` 真实回显（首尾行；中间还有 5 行无人值守权限边界提示，上屏可截断但要带 `…`）：`added 日报 (daily at 09:00)` … `next due: 2026-12-22 09:00` … `tasks run on schedule only while the Zen desktop app is open`。

### 5.3 屏上文本白名单 / 黑名单

**可以上屏大字**：`zenagent 0.22.1` · `zen` · `zen --no-tui` · `zen rpc` · `zen acp` · `zen doctor` · `zen bot test` · `plan / ask / auto` · `fast / balanced / strong` · `uv tool install "zenagent-py[cli]"` · `daily 09:00` / `every 5m` / `cron "0 9 * * 1-5"` · `/goal --check "pytest -q"` · `/reload` · `/swarm` · `/router on` · `PROTOCOL_VERSION = 5` · `8 个包 / 108 个包`（带角标）· 工具名短清单。

**别上屏**：`zen --help` 全量 60+ 行；`zen usage` 汇总（含个人花费）；`zen sessions list` 标题列（含真实会话标题）；doctor 里的 `/Users/mac/…` 路径与 `settings.json · 5 keys`；`zen -p` 的真实应答文本（需联网，HTML 里模拟=伪造）；旧口径「五层」「四个面」「每项目一个 daemon」「MIT 许可」「451 KB」「143 模型」「两套适配器」。

### 5.4 建议补拍（不阻塞出片）

1. **Trace 视图截图**（高）：`docs/posts/assets/05-trace.png` 是 12 月初旧壳；照 `desktop/scripts/screenshots.mjs` 加一个 shot（Chat→Trace 切换）即可，同样标注 fixture。
2. **TUI 真录屏**（高）：仓库里**零**终端画面；`zen` TUI（转录/工具卡/todo HUD/ctrl+b 侧栏）值得 3–5 s 用隔离 HOME 录制。
3. **Swarm 面板 / Bot 工作台 / Provider Router 设置卡截图**（中）：v0.22 新增，现有截图里没有。

---

## 6. 交给 OpenMotion skill 的交接说明

**最少输入（喂给 `openmotion-director`）：**

1. §0 规格表（90.0 s / 150 拍 / 1920×1080 / 30 fps / 无旁白 / 100 BPM 原创配乐）
2. §1 主线 + 对比句
3. §4 分镜表（16 场，含每场时间、文件名、主/副文案、画面构成、强调色）
4. §5 素材清单 + 真实命令输出样本
5. 校验目标：`hyperframes lint` 0 error / 0 warning；`hyperframes check --at … --at-transitions` 全类通过（布局 info 可保留）；`hyperframes snapshot --review` 每场起/中 + 每处切缝 + 手机宽 contact sheet；export `audio=required` 后 `ffprobe` 验 1920×1080 / 30 fps / 90.000 s / 2700 帧 / AAC stereo；`ffmpeg -xerror -f null -` 全解码 exit 0；音轨 `ebur128` / `volumedetect`

**真实踩过的坑（来自 JustGit 中文版工程）：**

- `@font-face` 要写进**每个** composition，漏一处该场回退系统字体。
- 每场一个 `<template>` + 每场注册 `window.__timelines["<composition-id>"] = tl`（GSAP `paused:true`）；`index.html` 只挂 `data-composition-src`，不内联动画。
- 音频资产先导入工程（`assets/imported/<uuid>.wav`）再用 `<audio>` 引用，音量设在 asset 上。
- 截图作为 `<img>` 放进 `#world`（CSS 固定世界尺寸，容器标 `data-layout-allow-overflow`），相机 push 用 GSAP `fromTo(x/y/scale)` 0.78–0.85 s `power3.inOut`；高亮框是绝对定位空 div（`opacity 0→1 + scale 0.975→1`，0.26 s），坐标写死在截图的 CSS px 空间里——**换截图就要重标坐标**。ZenAgent 的 `desktop-chat.png` 是 1440×1140@2x（比例偏高），要么半宽并排、要么用 JustGit 的 push-in 语法。
- 状态切换（如 hover→composer）用两张真实截图同一位置硬切，**不做**绘制式假打字。
- `hyperframes lint` 对中文按字数计词，craft 类会出 `line_unread` 启发式 warning（JustGit 版 5 条），不是渲染错误；核对静帧后放行即可。
- 大字 `white-space:nowrap`，总宽 ≤1728 px（1920 − 96×2 边距）；Noto 900 在 100–146 px 时 12 字以内安全。
- 切点纪律：`index.html` 每场 `data-start`/`data-duration` 必须落 0.6 s 网格且累计 **90.0 s 整**。

---

## 7. 事实校正（v1 调研中核出的错，已改）

| 项 | v1 说法 | 核实结果（2026-12-21，main @ b21d9fb7） |
|---|---|---|
| 内核面行数 | 71 文件 / 18,587 行 | **71 文件 / 20,903 行**（`wc -l`）；`zenagent/` 合计 384 文件 / 103,107 行 |
| bot 渠道 | 「只有 feishu/dingtalk/mock」 | 注册表有 **4** 个：feishu、dingtalk、**web**（本地 HTTP/SSE，需 `[bot]` extra）、mock；`docs/guide/bot.md:15,47` 漏列 web；README:112 并不超前 |
| `/goal` 写法 | 两种写法混用 | 交互 `/goal --check "<cmd>" <objective>`；无头 `zen --goal --goal-check "<cmd>" -p "…"`；**`--budget` 已删除**（`state.py:649-652`） |
| 许可 | 「MIT」/「非商用」 | **MITNC-1.0 = MIT + NO CLAUDE**：允许商用与转售，仅排除 Anthropic 及其关联方/代理人/爬虫；**非 OSI** |
| 命令数 | 60 / 62 / 54 并存 | 注册表实测 **62**（README:109/163 正确）；`docs/guide/commands.md:3` 的 60 是残留 |
| 自动化调度 | README 三处 "per-project daemon" | 现况：调度器内嵌桌面应用后端，应用关了任务停（`docs/guide/automations.md:4`）；`zen daemon` 已退役（`cli/main.py:654`） |
| 工具数 | 「固定 24」 | 24 成立于「空 git 仓 + 默认配置 + PATH 有 `gh`」，否则 23；随插件/MCP 变化 |
| 截图 | 未声明来源 | 4 张均为 fixture（`desktop/README.md:142`），需角标「演示数据」 |
| 旧文章数字 | 451 KB / 17 provider / 143 模型 / 两套适配器 / 无 OS 沙箱 | 全部已过时（1.23 MB / 17 provider · **229** 模型 / 4 适配器 / v0.19.1 起有 Seatbelt+bubblewrap）——**只引旧文的原则句**（不放无出处分数、成熟度落后） |

**非片内、但建议顺手修的仓库陈旧文案**（不影响出片）：`docs/.vitepress/config.mts:101` 页脚「基于 MIT License 开源」；`docs/guide/commands.md:3`「60 条」及 `:96/113` 的 `--budget N`；`docs/guide/tools-permissions.md:14` 的旧工具名 `task`（注册表已拆成 `subagent` / `subagent_control`）；`README.md:98/111/165` 的 "per-project daemon"。

---

## 8. 发布前复核清单

- [ ] `zen --version` 输出与 s10 一致（现 `zenagent 0.22.1`）；已发布新版本就改这一行与 §0 基线
- [ ] 许可文案仍是「MITNC-1.0（MIT + NO CLAUDE）」，片中不出现单独「MIT」
- [ ] 对比数字（8 / 18 / 108 / 322，含自身口径）重新跑一次 `uv pip compile --python-version 3.12` 并把日期角标改成当天
- [ ] 对比句与矩阵里没有「唯一/最强」与任何 benchmark 分数
- [ ] 三张截图角标「演示数据 / 界面为当前版本」
- [ ] 片尾 CTA、PyPI 名、许可证、三平台文案与 README 一致
- [ ] `hyperframes lint` 0 error/0 warning、`check` 全类通过、导出 90.000 s / 2700 帧 / AAC stereo
