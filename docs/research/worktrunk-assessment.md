# Worktrunk 调研：能力、与 ZenAgent 的契合度、嵌入建议

> 日期：2026-12-15。对象：`max-sixty/worktrunk`，main@`03fd95f`，最新发布 v0.85.1（2026-12-13）。
> 方法：工作区 `git worktree` 行为的代码核对 + worktrunk 当前源码/文档 + GitHub 仓库数据。
> 结论先行：**值得接，但只值得作为可选的「worktree 运维层」接；不是 zen agent 大规模并行的缺失拼图，也不建议替换现有的 subagent 隔离实现。**

## 1. 一句话结论

Worktrunk 是把 git worktree「做成像分支一样好用」的 **CLI 管理层**：负责建/切/列/合并/清理 worktree，以及围绕生命周期的 hooks、缓存复制和状态展示。它为并行 AI Agent 设计，但**它不是 orchestrator**：不管理任务、会话、配额、合并审阅队列，也不解决并发冲突。

对 ZenAgent：

- 已经有最小闭环：subagent 的 `worktree: true` 用 `git worktree add --detach` 做了一个隔离 worktree，结束后自动删或留分支；`/worktrees` 只读查看。**正确性上不缺 worktrunk**。
- 有真实增量的是**体验与运维层**：`wt list --format=json` 的结构化状态、可配置的目录模板、setup/cleanup hooks、`copy-ignored`（APFS 上 reflink，省掉每个 Agent 重装 node_modules/.venv）、`merge`/`remove` 流水线、PR/CI 状态、agent 活动标记。
- 不建议作为硬依赖（zen 的卖点是纯 Python、一个运行时依赖 httpx）；也不建议先从 subagent 的 WorktreeLease 开刀。
- 建议顺序：**0 代码试用 → 只读 JSON 适配 → 用户可见的 worktree 创建/合并动作 → 最后才考虑 subagent 的 worktree provider**。只读层是性价比最高、风险最低的一步。

## 2. 项目现状（截至 2026-12-15）

| 项 | 数据 |
|---|---|
| 仓库 | <https://github.com/max-sixty/worktrunk> |
| 定位 | "Git worktree management for parallel AI agent workflows" |
| 实现 / 许可 | Rust（edition 2024） / `MIT OR Apache-2.0` |
| 创建时间 | 2025-10-17 |
| Star / fork | 13,030 / 532 |
| 贡献者 / open issues（GitHub 计数，含 PR） | 97 / 28 |
| 发布节奏 | 至少 100 个 release；最新 v0.85.1 发布于 2026-12-13；main 最新提交 2026-12-14 |
| 系统前提 | Git ≥ 2.43；Windows 需要 Git Bash；cargo 默认特性还需要 C 编译器做 bash 语法高亮 |
| 安装 | Homebrew、Cargo、winget、pacman、conda、`uv tool install worktrunk` |

仓库非常活跃：release 密集，issue/PR 响应快；README 自称「最流行的 git worktree manager」，这是作者口径，没有独立数据佐证，但 star 数和发布频率至少说明它已是这个细分里最受关注的项目之一。

## 3. 它到底提供了什么

### 3.1 核心命令

| 命令 | 作用 |
|---|---|
| `wt switch` | 按分支名（或路径）切到 worktree；`--create` 分支不存在就建。支持 `^` 默认分支、`@` 当前、`-` 上一个、`pr:123`/`mr:123`。没有参数时是带预览的交互 picker。 |
| `wt list` | 列出 worktree 及脏状态、相对默认分支/upstream 的 ahead/behind、行数、PR/CI（`--full`）、自定义列；`--format=json` 给脚本用；`--minimal` 面向很多 worktree 的快速列表。 |
| `wt remove` | 安全删 worktree / 分支；dirty 默认拒绝，`--force` 先备份到 `refs/wt-backup/<branch>`；支持批量与 prune。 |
| `wt merge` | 本地集成：默认 commit → squash → rebase → fast-forward 到目标分支 → 删源 worktree+分支；每步都有 `--no-*`。 |
| `wt step …` | 单步能力：`commit`、`squash`、`rebase`、`push`、`diff`、`copy-ignored`、`eval`、`for-each`、`promote`、`prune`、`relocate`、`tether`。 |
| `wt hook` / `wt config` | 手动跑 hook；配置、shell 集成、别名、每分支 state/vars、agent 插件安装等。 |

### 3.2 真正有意思的「粘合层」

- **路径模板**：`worktree-path = "{{ repo_path }}/.worktrees/{{ branch | sanitize }}"` 之类，目录由分支推导；默认是 sibling `<repo>.<branch>`。可按 owner/repo 做多仓库用户级配置。
- **10 个生命周期 hook**：`pre/post-` × `switch / start / commit / merge / remove`。支持单命令、并发表、`[[hook]]` 串行流水线，模板变量非常全（`branch`、`worktree_path`、`base`、`target`、`primary_worktree_path`、`vars.*` 等），还有 `hash_port` 给每个 worktree 稳定端口。项目 hooks 在 `.config/wt.toml`，首次运行需审批（无 TTY 时退出码 3）；用户 hooks 在 `~/.config/worktrunk/config.toml`。
- **`wt step copy-ignored`**：把 gitignored 的构建缓存/依赖复制到新 worktree；APFS / btrfs / XFS / ReFS 上用 reflink（写时复制），ext4 / NTFS 退化为全量拷贝。可配 `.worktreeinclude` 或 `include`/`exclude`。这是大量 worktree 时最直接的省时省盘能力之一。
- **LLM 生成 commit message / 分支摘要**（可配置命令，支持 Claude Code/Codex/OpenCode 等）。
- **forge 集成**：`wt switch pr:123` checkout PR；`wt list --full` 带 CI/PR/review 状态，靠 `gh`/`glab`/`tea`/`az`。
- **Agent 插件**：Claude Code、Codex、Copilot CLI、OpenCode、Pi、oh-my-pi、Antigravity。能力分档：配置 skill / 活动标记（🤖 工作中、💬 等待）/ worktree 隔离（只有 Claude Code 和 OpenCode 的 hook API 能接住 WorktreeCreate/Remove）/ statusline。对「没有专属插件的 agent CLI」，文档给了手动状态标记的方法：`wt config state marker set "🤖"` → `"💬"` → `clear`。
- **Hook 安全模型**：项目 hook 需审批并在 `~/.config/worktrunk/approvals.toml` 记录；`--yes` 跳过审批（自动化用），`--no-hooks` 跳过所有 hooks。所有 hook/LLM 命令记在 `.git/wt/logs/commands.jsonl`。
- **exit code 有语义**：0 成功；2 参数/repo 状态不允许（如分支存在、dirty、rebase 冲突）；3 需要审批；4 hook/for-each/LLM 失败；5 底层 git/gh 失败；6 目标路径已有别的 worktree。读 stdout 时注意：`wt switch --format json` 即使以非零退出，也可能已产出部分结果 JSON。

### 3.3 给程序接入的正式接口

- 有 JSON 输出：`wt list --format=json`（当前 schema 2，schema 地址 `worktrunk.dev/schema/list-v2.json`）、`wt switch --format=json`（`{action: created|existing|already_at, branch, path, created_branch?, base_branch?, from_remote?}`）、`wt remove --format=json`、`wt step commit/squash/copy-ignored/prune/for-each` 等的 JSON。
- `wt switch --format=json` 文档里明说是「Designed for tool integration (e.g., Claude Code WorktreeCreate hooks)」。
- **没有稳定库 API**：`src/lib.rs` 顶部明确写 "Worktrunk is a CLI tool ... The library API is not stable." 所以嵌入应走 CLI + JSON 子进程，不要在 zen 的 Rust/Tauri 侧 link 它。
- 有独立的 **agent skill / plugin 目录与文档**（`skills/`、`.claude-plugin` 等），可以直接复用其中的工作流，不用抄代码。

## 4. ZenAgent 现在有什么、缺什么

### 4.1 已有的 worktree 触点

| 位置 | 现状 |
|---|---|
| `zenagent/subagent/worktree.py:76` `create_isolated_worktree` | 在系统临时目录下 `mkdtemp`，`git worktree add --detach <tmp>/worktree HEAD`；返回 `WorktreeLease(path, repo_root, label, short_id, base_sha, branch=None)`。 |
| `zenagent/subagent/worktree.py:163` `finalize_isolated_worktree` | 没改动、没新 commit → 删除并清理临时目录；否则 `git checkout -b zenagent/subagent/<label>-<shortid>`，保留并收集 `changed_files` / `diff_stat`。 |
| `zenagent/subagent/tools.py:603` `subagent` 工具 | `worktree: true` 是 opt-in，且要求 `auto` 权限模式；`async: true` 可并行。默认共享工作目录。prompt 明说并行 worker 不可写同一文件，除非开 worktree。 |
| `zenagent/subagent/policy.py:60` `wrap_worktree_gate` | 把子代理对 `path` 参数的写限制在 worktree root，再叠加父级权限 gate。 |
| `zenagent/app/workspace.py:376` `worktree_overview` | 基于 `git worktree list --porcelain` 的只读总览（PATH 引擎、branch、HEAD、bare/current 等）。 |
| `zenagent/cli/tui/screens/worktrees.py` 与 `zenagent/cli/rpc/ops_git.py:91` | TUI `/worktrees` 是只读 modal；切换要重启（`--cwd`），desktop 的 git_worktrees 也读同一个 overview。 |
| 历史 | `5cece7d0`（2026-11-25）删除了 zen 和 swarm 两个 orchestrator；README 明确「One session, one agent」，子代理是同一 session 内的工具。 |

### 4.2 差距对照

| 能力 | Zen 现在 | Worktrunk | 判断 |
|---|---|---|---|
| 写隔离 | ✔ detached worktree + 写路径 gate | ✔ 也支持 worktree | 已有，不用替换 |
| 命名 / 可发现的持久 worktree | 只在有改动后建分支，目录是临时目录 | 分支即身份，路径模板化，列表可见 | 有用；适合用户级 workspace，不适合直接塞给现有 lease |
| 状态仪表盘 | git porcelain：path/branch/HEAD 级别 | dirty、ahead/behind、行数、PR/CI、LLM 摘要、活动标记 | **P1 只读接入最合适** |
| 依赖 / 缓存 / 环境初始化 | 无 | pre-start / post-start hooks，copy-ignored（reflink） | 有实际价值，但要过权限与安全 |
| 合并 / 清理 | 手动 git / 用户自己来 | `wt merge` 全流水线 + `wt remove/prune` | 有价值但破坏性操作，必须显式触发 |
| 任务队列 / 调度 / 配额 | subagent async + 运行时预算（worktrunk 不管） | 没有 | 都不解决「大规模调度」 |
| 并发冲突 / 审阅 / 合并队列 | 无专门机制 | 无（只做 git 层面的 rebase/merge） | 真正的「大规模」要在 zen 层自己做 |
| 活动展示 | 自己的 session 面板 | `wt list` 的 🤖/💬 marker | 小而有用的联动 |

**结论**：worktrunk 对 zen 的帮助是「把多个 worktree 变成可运营的东西」，不是「让 zen 获得并行能力」。zen 已有并行原语（async subagent + 可选 worktree）；如果产品方向回到大团队并发，该补的第一块是 zen 自己的 workspace 调度/审阅/集成队列，worktrunk 只是其中可选的 git 底层。

## 5. 建议的嵌入路线（由轻到重）

### P0 — 0 代码，先验证是不是真痛点（今天就能做）

```bash
# 交互：建 worktree 并直接在它里面启动 zen
wt switch --create feat-x --base=@ --no-hooks -x zen -- -p "实现 X" --mode auto

# 或者分步：拿 JSON 的 path，再用 zen 的 cwd
wt switch --create feat-x --base=@ --no-hooks --no-cd --format=json
zen --cwd <返回的 .path> -p "实现 X" --mode auto
```

要点：

- 必须加 `--base=@`：`wt switch --create` 默认**从默认分支**切，而 zen 现在的 lease 从**当前 HEAD** 切（`create_isolated_worktree` 里是 `... HEAD`）。两者语义不同；不加会把子任务从 main 重新开始。
- `--no-hooks`：不让仓库里的 `.config/wt.toml` 命令在自动流程里执行。开了 `-x` 仍会执行显式给的那个程序。
- `--no-cd`：不需要 shell integration；JSON 给绝对路径。`--format=json` 的 `path` 是后续一切操作的锚点。
- uncommitted changes 不会带过去（两边都是）。zen 现有 lease 也不带。
- `wt list` 默认的 `worktrees` 是 sibling 目录；已有 `.worktrees/` 用法的话，配 `worktree-path = "{{ repo_path }}/.worktrees/{{ branch | sanitize }}"` 对齐。
- 可选：用 zen 的 extension / plugin 订阅 turn 生命周期，按 worktrunk 的「无插件 agent」表调用 `wt config state marker set "🤖"` / `"💬"` / `clear`，`wt list` 就能显示哪个 worktree 正在跑 zen。

### P1 — 只读 JSON 适配（推荐第一项代码工作，约半天到一天）

用 worktrunk 作为 `worktree_overview` 的**可选 enrichment**，失败自动回退现有 git 实现：

1. 新增 `zenagent/app/worktrunk.py`（或放 `zenagent/git/`，取决于包边界）：
   - `available()`：`shutil.which("wt")`，必要时 `wt --version` 和 Git >= 2.43 检查；结果缓存。
   - `worktree_list(root) -> dict | None`：用 `asyncio.create_subprocess_exec("wt", "list", "--format=json", "--minimal", cwd=root, ...)`，超时（如 2–3s）、只收 JSON、校验 `schema == 2`，任何异常返回 `None`。
   - `--minimal` 只出 branch/path/head/custom columns，速度快，适合每次打开 `/worktrees`；普通 JSON 才带 dirty/changes/ahead/behind，按需选择。`--full` 会走 forge/LLM 网络，绝不设为默认。
   - **不要解析文本表格/ANSI**；字段语义以 schema 2 为准，`display` 只是给人看的渲染字符串。
2. 接入点：`worktree_overview`（`zenagent/app/workspace.py:376`）可在 provider 可用时合并字段（例如 `changes`、`default_branch.ahead/behind`、`upstream`、`locked`、`marker`）；TUI modal 和 `ops_git.py:91` 的 `git_worktrees` RPC 自动受益（desktop 也走这个 RPC）。`worktree_paths` 仍以 git 结果为安全边界，不要让 JSON 列表绕过它。
3. 配置：新增 `[worktree] provider = "git" | "worktrunk"`（默认 `git`；示例值是提案，不是现状）。只有显式选 worktrunk 才调外部命令。
4. 测试：schema 2 fixture、二进制缺失、非法/旧 schema、超时、非零 exit、schema 变化 → 全部断言回退 `git worktree list --porcelain` 成功。别让 worktrunk 失败影响现有功能。

### P2 — 用户可见的创建 / 合并 / 清理动作（另一个可选层）

- 新动作（TUI 命令或 RPC op）：`wt switch --create <branch> --base=@ --no-cd --no-hooks --format=json`。
  - 校验返回 `action == "created"`；`existing` / `already_at` 不能当成功新建——那意味着撞上别人的 worktree，会两个 agent 共用同一目录。
  - 用返回的 `path` 新建 session / 或让用户重启 `--cwd`。不要让当前 cwd-bound session 偷偷切走。
  - 对非零 exit 也要先看 stdout 是否有结果 JSON（文档明确说明部分成功也会输出）。
  - 映射 exit code：2=输入/repo 状态不允许；3=需要审批 → 视为被拒，不能自动重试 `--yes`；6=路径被占。
- 合并/清理只在**用户显式动作**里用 `wt merge` / `wt remove`，不要自动挂钩到 subagent 完成事件。先读 `wt merge` 的默认流水线（commit → squash → rebase → fast-forward → 删 worktree & branch），可保留 `--no-remove`；rebase 冲突留在源 worktree。
- Hooks 仍默认关；若允许项目 hooks，要经过 zen 自身的权限模型（工作区外部命令审批 + 沙箱），不要用 `--yes` 绕过。因为 hook 是仓库自带的任意 shell 命令，这是新的执行面。

### P3 — 只在需要时：把 subagent 的 WorktreeLease 做成可插拔 provider

现在的 `zenagent/subagent/worktree.py` 与 worktrunk 的语义并不完全对齐。要接，至少做：

- 抽 `WorktreeBackend` 协议（create / inspect / finalize / remove / resume），默认仍用现有 git 实现，`[worktree] provider = "worktrunk"` 才换。
- worktrunk 实现创建：`wt switch --create zenagent/subagent/<label>-<id> --base=@ --no-cd --no-hooks --format=json`，从 stdout 的 `path` 生成 lease。worktrunk 是**分支为中心**的（分支一开始就存在），zen 现在是**detached → 完成后才分支**，需要统一命名、避免碰撞，并重写「无改动就删 + 删分支」的 finalize。
- base 语义要钉死：`--base=@` 的 `@` 在 detached 状态是否可用、或改用 `--base=<sha>`，要单独写测试；当前 `base_sha` 还会用于 diff/stat 与 resume。
- `SubagentMeta` 要记 provider（不只是 path/branch/base_sha），resume 时按 provider 决定 reuse。`wrap_worktree_gate` 和权限检查不因此放松。
- 更大的问题：当前 `worktree: true` 只是 opt-in，并且只在 `auto` 下可用；如果真走到「几十个并行子代理」，还需要限制并发数、磁盘占用、同一 branch 的单写者、合并/审阅队列、失败回收——**这些 worktrunk 都没有**。不要因为接了 worktrunk 就以为得到「大规模多 Agent」。

## 6. 风险与边界清单

| 风险 | 说明 / 缓解 |
|---|---|
| 外部二进制依赖 | zen 目前「1 个运行时依赖 httpx」；worktrunk 是 Rust 二进制。做成可选探测 + `git` fallback，绝不默认依赖。 |
| 接口/版本漂移 | 100+ releases；JSON schema 有版本（v2）但版本密集。只支持 schema 2、要求最低版本、失败回退；不要用 Rust 库 API（作者声明不稳定）。 |
| 任意命令执行面 | `.config/wt.toml` 的项目 hooks 是仓库代码。默认 `--no-hooks`；审批退出码 3 要当拒绝；绝不自动 `--yes`。用户 hooks（`~/.config`）无需审批，也要意识到这层。 |
| 默认 base 不是 HEAD | `wt switch -c` 默认从默认分支切；zen 从 HEAD 切。必须 `--base=@` 或有测试的等价写法。 |
| 分支即身份 / 撞 branch | `wt switch -c` 撞已有分支会失败；`wt switch <branch>` 可能复用人家的 worktree。把 action 订死为 developed/created 验证；命名空间用 zen 前缀 + 唯一 id。 |
| `wt merge` 的删除行为 | 默认 squash/rebase 后删源 worktree 与分支。必须用户显式动作、可 `--no-remove`，不要自动接在 agent 结束之后。 |
| 磁盘 / 文件系统 | copy-ignored 只有 APFS/btrfs/XFS/ReFS 才 reflink；ext4/NTFS 是全量复制。`.worktreeinclude` 必须同时是 ignored 且被列出的文件才会复制。 |
| 平台 | Git ≥ 2.43；Windows Terminal 的 `wt` 别名会冲突（worktrunk 安装 `git-wt` 并要 Git Bash）。zen 的 Windows 路径也要测。 |
| 隔离 ≠ 安全 | worktree 只是工作目录隔离；两个 worktree 共用同一 `.git`、对象库、网络/端口/数据库。zen 的 path gate 也不是安全沙箱。 |
| 「大规模」的空缺 | 没有任务调度、并发配额、合并队列、审阅、分布式租约、冲突解决。`wt step for-each` 是顺序执行，不是并行编排器。 |

## 7. 建议

1. **先做 P0，用一周验证痛点**：有没有「worktree 建好后依赖要重装 / 清理难 / 看不到谁在改什么」的反复抱怨。没有就不做代码。
2. **要做就先做 P1**（只读、可回退、半天到一天）。这是唯一可以直接说「稳赚」的接入点：既覆盖 `/worktrees` 的价值，也不动 subagent 的关键路径。改动中心在 `zenagent/app/workspace.py` 和 RPC/TUI 的展示层。
3. **subagent 的 WorktreeLease 暂不动**。它的 detached + 完成后分支 + 自动清理是一个自洽、且已经有测试的生命周期；换成 worktrunk 的 branch-first 语义要付迁移与测试成本，收益只在高频建 worktree 的团队才显著。等 P1/P2 有真实反馈再谈 P3。
4. **「大规模」如果真的立项**，先写 zen 自己的 workspace 协调层（分配、配额、单写者、集成队列、审阅），worktrunk 只是它下面的可替换 provider。不要买椟还珠，把一个 git worktree CLI 当成 multi-agent orchestrator。
